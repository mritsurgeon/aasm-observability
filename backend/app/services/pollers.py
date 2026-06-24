"""
Background telemetry pollers — Event Hub (Copilot Studio) and O365 (M365 Copilot).

Both run as asyncio tasks started from the FastAPI lifespan. They are
config-driven: each loop reads its row from `integration_config` and stays
idle (re-checking periodically) until the integration is enabled with valid
settings. Heavy Azure SDKs are imported lazily inside the loops so the service
boots fine without them installed.

This intentionally uses plain asyncio tasks rather than Celery/Redis — it keeps
the deployment to the existing Postgres + Neo4j footprint and the polling
workload (a single consumer + a periodic HTTP pull) does not need a broker.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from app.database import get_pg
from app.services.telemetry_ingestion import (
    AgentType,
    normalize_purview,
    normalize_app_insights,
    normalize_app_insights_foundry,
    copilot_studio_bot_name,
    _parse_dt,
)
from app.services.graph_copilot import (
    GraphTokenProvider,
    GRAPH_SCOPE,
    window_around,
    fetch_all_user_interactions,
    pair_interactions,
    select_pair,
    enrich_interaction,
)

log = logging.getLogger(__name__)

_tasks: list[asyncio.Task] = []
IDLE_RECHECK_SECONDS = 30
O365_POLL_SECONDS = 60
O365_LOOKBACK_MINUTES = 10


async def _load_config(kind: str) -> Optional[dict[str, Any]]:
    """Return config dict if the integration is enabled, else None."""
    try:
        pg = await get_pg()
        row = await pg.fetchrow(
            "SELECT config, enabled FROM integration_config WHERE kind = $1", kind
        )
    except Exception:
        return None
    if not row or not row["enabled"]:
        return None
    return dict(row["config"] or {})


# ── O365 Management Activity API poller (M365 Copilot) ───────────────────────────

# How far either side of an audit event's CreationTime to search Graph for the
# matching interaction, absorbing clock skew between the two services.
GRAPH_WINDOW = timedelta(minutes=10)


async def _enrich_from_graph(http, provider: GraphTokenProvider, event: dict[str, Any], unified) -> None:
    """
    Best-effort enrichment: the O365 audit feed carries no prompt/response text,
    so look the interaction up in Graph (by the event's user + a window around its
    CreationTime) and merge the real prompt/response in. Any failure (missing
    consent, throttling, no match) is logged and swallowed — the metadata-only
    record is still stored.
    """
    user_id = event.get("UserId") or event.get("UserKey")
    if not user_id:
        return
    try:
        creation = _parse_dt(event.get("CreationTime"))
        start, end = window_around(creation, before=GRAPH_WINDOW, after=GRAPH_WINDOW)
        records = await fetch_all_user_interactions(http, provider, user_id, start, end)
        pairs = pair_interactions(records)
        thread_id = (event.get("CopilotEventData") or {}).get("ThreadId")
        pair = select_pair(pairs, thread_id=thread_id, creation_time=creation)
        log.info(
            "Graph enrichment for user %s @ %s: %d records, %d pairs, matched=%s",
            user_id, event.get("CreationTime"), len(records), len(pairs), bool(pair),
        )
        if pair:
            enrich_interaction(unified, pair)
    except Exception as exc:
        log.warning("Graph enrichment failed for user %s (storing metadata only): %s", user_id, exc)


def _graph_provider_for(cfg: dict[str, Any]) -> Optional[GraphTokenProvider]:
    """Build a Graph token provider when enrichment is enabled and credentials exist."""
    if not cfg.get("graph_enrichment"):
        return None
    if not (cfg.get("tenant_id") and cfg.get("client_id") and cfg.get("client_secret")):
        return None
    return GraphTokenProvider(
        cfg["tenant_id"], cfg["client_id"], cfg["client_secret"], scope=GRAPH_SCOPE
    )


async def _o365_token(http, cfg: dict[str, Any]) -> str:
    resp = await http.post(
        f"https://login.microsoftonline.com/{cfg['tenant_id']}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": cfg["client_id"],
            "client_secret": cfg.get("client_secret"),
            "scope": "https://manage.office.com/.default",
        },
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


async def _o365_loop() -> None:
    import httpx
    from app.telemetry import store_interaction

    content_type = "Audit.General"  # CopilotInteraction events surface here
    graph_provider: Optional[GraphTokenProvider] = None
    graph_creds: Optional[tuple] = None
    while True:
        cfg = await _load_config("o365")
        if not cfg:
            await asyncio.sleep(IDLE_RECHECK_SECONDS)
            continue
        try:
            # Reuse one Graph token provider across polls so its token cache
            # survives; rebuild only when enrichment toggles or credentials change.
            creds = (cfg.get("tenant_id"), cfg.get("client_id"),
                     cfg.get("client_secret"), bool(cfg.get("graph_enrichment")))
            if creds != graph_creds:
                graph_provider = _graph_provider_for(cfg)
                graph_creds = creds
            tenant = cfg["tenant_id"]
            base = f"https://manage.office.com/api/v1.0/{tenant}/activity/feed"
            async with httpx.AsyncClient(timeout=30) as http:
                token = await _o365_token(http, cfg)
                headers = {"Authorization": f"Bearer {token}"}

                # Ensure the subscription exists (idempotent — 400 if already on).
                await http.post(f"{base}/subscriptions/start",
                                params={"contentType": content_type}, headers=headers)

                # The Management Activity API requires startTime AND endTime to be
                # supplied together within a <=24h window (or both omitted); sending
                # only startTime returns HTTP 400 (AF20055) and no content is ever
                # fetched. Look back O365_LOOKBACK_MINUTES on each pass.
                now = datetime.now(timezone.utc)
                fmt = "%Y-%m-%dT%H:%M:%S"
                params = {
                    "contentType": content_type,
                    "startTime": (now - timedelta(minutes=O365_LOOKBACK_MINUTES)).strftime(fmt),
                    "endTime": now.strftime(fmt),
                }
                # Content listings paginate via the NextPageUri response header.
                next_url: Optional[str] = f"{base}/subscriptions/content"
                while next_url:
                    listing = await http.get(next_url, params=params if next_url.endswith("/content") else None,
                                             headers=headers)
                    listing.raise_for_status()
                    for blob in listing.json():
                        content = await http.get(blob["contentUri"], headers=headers)
                        for event in content.json():
                            if event.get("Operation") != "CopilotInteraction":
                                continue
                            # Copilot Studio agents are observed via the App Insights
                            # (studio) feed, which carries their prompt/response. The
                            # O365 audit only yields blank metadata for them and Graph
                            # cannot enrich them (getAllEnterpriseInteractions covers
                            # M365 Copilot, not Studio agents), so skip them here —
                            # Graph enrichment runs for M365 Copilot only.
                            app_identity = event.get("AppIdentity") or event.get("ApplicationId")
                            if copilot_studio_bot_name(app_identity if isinstance(app_identity, str) else None):
                                continue
                            unified = normalize_purview(event)
                            if graph_provider is not None:
                                await _enrich_from_graph(http, graph_provider, event, unified)
                            await store_interaction(unified)
                    next_url = listing.headers.get("NextPageUri")
            await asyncio.sleep(O365_POLL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("O365 poller error (retry in %ss): %s", IDLE_RECHECK_SECONDS, exc)
            await asyncio.sleep(IDLE_RECHECK_SECONDS)


# ── Application Insights poller (Copilot Studio + Azure AI Foundry via KQL) ──────

# The App Insights query REST API; the AAD scope for bearer-token auth.
APPINSIGHTS_QUERY_URL = "https://api.applicationinsights.io/v1/apps/{app_id}/query"
APPINSIGHTS_SCOPE = "https://api.applicationinsights.io/.default"
APPINSIGHTS_POLL_SECONDS = 120

# ── Static KQL ────────────────────────────────────────────────────────────────-
# These are the *only* queries the poller runs — deliberately baked in, not
# user-editable, so the column contract the normalizer depends on can't drift.
# Each query MUST keep projecting this canonical, flat set of column names (the
# normalizer reads them by name):
#   timestamp, id, operation_Id, agent_name, agent_id, user, application,
#   operation, model, prompt, completion, prompt_tokens, completion_tokens,
#   duration_ms, success
# They carry their own `ago()` window (matched to the poll interval, with a small
# overlap — re-fetched rows upsert by interaction_id, so overlap is harmless).
#
# To refine against a live resource before freezing a change, use
# `backend/scripts/appinsights_query.py` (raw rows + normalized output), then
# paste the validated query back here.

# Azure AI Foundry agents emit OpenTelemetry gen_ai spans into `dependencies`
# (tagged microsoft.foundry=True). Each row IS a span — an `invoke_agent`
# (agent-level root) plus one or more `chat` (LLM) / tool / retrieval children
# sharing an operation_Id and linked by operation_ParentId. We fetch the raw
# spans and let `normalize_app_insights_foundry()` group them by operation_Id
# into one interaction *with* its full span tree (for the Trace Inspector
# waterfall), the way the OTLP normalizer does. Messages arrive as the gen_ai
# message-array JSON; the normalizer flattens them to text.
FOUNDRY_KQL = """\
dependencies
| where timestamp > ago(10m)
| where tostring(customDimensions['microsoft.foundry']) == 'True'
| project timestamp, operation_Id, id, operation_ParentId, name, duration, success,
          op = tostring(customDimensions['gen_ai.operation.name']),
          span_type = tostring(customDimensions['span_type']),
          agent_name = tostring(customDimensions['gen_ai.agent.name']),
          agent_id = tostring(customDimensions['gen_ai.agent.id']),
          model = tostring(customDimensions['gen_ai.response.model']),
          tool = tostring(customDimensions['gen_ai.tool.name']),
          input_messages = tostring(customDimensions['gen_ai.input.messages']),
          output_messages = tostring(customDimensions['gen_ai.output.messages']),
          prompt_tokens = toint(customDimensions['gen_ai.usage.input_tokens']),
          completion_tokens = toint(customDimensions['gen_ai.usage.output_tokens'])
| order by operation_Id asc, timestamp asc
"""

# Copilot Studio writes one `customEvents` row per channel activity. A user turn
# is a `BotMessageReceived` (the prompt, in customDimensions.text) answered by a
# `BotMessageSend` whose `replyActivityId` points back at the received activity —
# so we left-join them into one prompt/response record. The bot name lives in
# cloud_RoleInstance; latency = the gap between the two activities.
STUDIO_KQL = """\
let sends = customEvents
    | where name == 'BotMessageSend'
    | project replyTo = tostring(customDimensions['replyActivityId']),
              completion = tostring(customDimensions['text']),
              sendTime = timestamp;
customEvents
| where timestamp > ago(10m)
| where name == 'BotMessageReceived'
| where isnotempty(tostring(customDimensions['text']))
| project timestamp,
          activityId = tostring(customDimensions['activityId']),
          operation_Id = tostring(customDimensions['conversationId']),
          agent_name = cloud_RoleInstance,
          user = user_Id,
          application = tostring(customDimensions['channelId']),
          prompt = tostring(customDimensions['text'])
| join kind=leftouter sends on $left.activityId == $right.replyTo
| extend duration_ms = todouble(datetime_diff('millisecond', sendTime, timestamp)),
         operation = 'DialogTurn'
| project timestamp, id = activityId, operation_Id, agent_name, user,
          application, operation, prompt, completion, duration_ms
"""


async def _aad_token(http, tenant: str, client_id: str, secret: Optional[str], scope: str) -> str:
    """Acquire an Entra ID app-only token via the client-credentials flow."""
    resp = await http.post(
        f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token",
        data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": secret,
            "scope": scope,
        },
    )
    resp.raise_for_status()
    return resp.json()["access_token"]


async def _appinsights_headers(http, cfg: dict[str, Any]) -> dict[str, str]:
    """
    Build the auth header for the App Insights query API — exactly one of two
    mutually exclusive methods, chosen by ``auth_method``:

      • "api_key" — the lightweight App Access ``x-api-key`` (single resource).
      • "entra"   — an Entra ID app-only bearer token; the app's service
                    principal needs the 'Monitoring Reader' role on the resource.

    Either way the resource itself is identified by ``app_id`` in the URL, not
    here. ``auth_method`` is honored explicitly so a previously-stored API key
    can never silently override a switch to Entra ID (and vice-versa). It
    defaults from whichever credential is present for backward compatibility.
    """
    method = cfg.get("auth_method") or ("api_key" if cfg.get("api_key") else "entra")

    if method == "api_key":
        api_key = cfg.get("api_key")
        if not api_key:
            raise ValueError("API key auth selected but no API key provided")
        return {"x-api-key": api_key}

    if not (cfg.get("tenant_id") and cfg.get("client_id") and cfg.get("client_secret")):
        raise ValueError("Entra ID auth selected but tenant_id + client_id + client_secret are not all set")
    token = await _aad_token(
        http, cfg["tenant_id"], cfg["client_id"], cfg.get("client_secret"), APPINSIGHTS_SCOPE
    )
    return {"Authorization": f"Bearer {token}"}


def _rows_to_records(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """
    Reconstruct standard records from the App Insights table response shape:
    ``tables[0].columns`` (names) zipped against each row in ``tables[0].rows``.
    """
    tables = payload.get("tables") or []
    if not tables:
        return []
    table = tables[0]
    cols = [c.get("name") for c in table.get("columns", [])]
    return [dict(zip(cols, row)) for row in table.get("rows", [])]


async def _run_kql(http, app_id: str, headers: dict[str, str], kql: str) -> list[dict[str, Any]]:
    """
    Execute one KQL query and return its rows as records. HTTP errors the PRD
    calls out are logged with clear context and swallowed (the loop retries on
    the next pass) so one bad query / transient throttle never kills the poller.
    """
    resp = await http.post(
        APPINSIGHTS_QUERY_URL.format(app_id=app_id), json={"query": kql}, headers=headers
    )

    if resp.status_code == 200:
        return _rows_to_records(resp.json())
    if resp.status_code == 400:
        log.warning("App Insights KQL rejected (400 Bad Query): %s", resp.text[:300])
    elif resp.status_code == 403:
        log.warning("App Insights query unauthorized (403): check the API key or grant the "
                    "app the 'Reader' role on the App Insights resource")
    elif resp.status_code == 429:
        retry = resp.headers.get("Retry-After")
        log.warning("App Insights rate limited (429); Retry-After=%s", retry)
        if retry and str(retry).isdigit():
            await asyncio.sleep(min(int(retry), 300))
    else:
        log.warning("App Insights query failed: %s %s", resp.status_code, resp.text[:300])
    return []


async def _appinsights_loop() -> None:
    import httpx
    from app.telemetry import store_interaction

    # One App Insights resource holds both Foundry agent traces and Copilot
    # Studio events. Foundry rows are individual spans grouped into one
    # interaction-with-waterfall per trace; Studio rows are already one
    # prompt/response turn each.
    while True:
        cfg = await _load_config("appinsights")
        if not cfg or not cfg.get("app_id"):
            await asyncio.sleep(IDLE_RECHECK_SECONDS)
            continue
        try:
            app_id = cfg["app_id"]
            async with httpx.AsyncClient(timeout=60) as http:
                headers = await _appinsights_headers(http, cfg)

                foundry_rows = await _run_kql(http, app_id, headers, FOUNDRY_KQL)
                for ix in normalize_app_insights_foundry(foundry_rows):
                    try:
                        await store_interaction(ix)
                    except Exception as exc:
                        log.warning("App Insights Foundry interaction failed: %s", exc)

                for rec in await _run_kql(http, app_id, headers, STUDIO_KQL):
                    try:
                        await store_interaction(normalize_app_insights(rec, source=AgentType.studio))
                    except Exception as exc:
                        log.warning("App Insights Studio record failed: %s", exc)
            await asyncio.sleep(APPINSIGHTS_POLL_SECONDS)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("App Insights poller error (retry in %ss): %s", IDLE_RECHECK_SECONDS, exc)
            await asyncio.sleep(IDLE_RECHECK_SECONDS)


# ── Lifecycle ────────────────────────────────────────────────────────────────--

def start_pollers() -> None:
    if _tasks:
        return
    _tasks.append(asyncio.create_task(_o365_loop(), name="o365-poller"))
    _tasks.append(asyncio.create_task(_appinsights_loop(), name="appinsights-poller"))
    log.info("Telemetry pollers started")


async def stop_pollers() -> None:
    for task in _tasks:
        task.cancel()
    for task in _tasks:
        try:
            await task
        except (asyncio.CancelledError, Exception):
            pass
    _tasks.clear()

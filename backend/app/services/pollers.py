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
from app.services.telemetry_ingestion import normalize_eventhub, normalize_purview, _parse_dt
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


# ── Event Hub poller (Copilot Studio / App Insights) ─────────────────────────────

async def _eventhub_loop() -> None:
    from app.telemetry import store_interaction  # avoid circular import at module load
    while True:
        cfg = await _load_config("eventhub")
        if not cfg:
            await asyncio.sleep(IDLE_RECHECK_SECONDS)
            continue
        try:
            from azure.eventhub.aio import EventHubConsumerClient  # lazy
            name = cfg.get("name")
            group = cfg.get("consumer_group", "$Default")
            conn = cfg.get("connection_string")
            if conn:
                client = EventHubConsumerClient.from_connection_string(
                    conn, consumer_group=group, eventhub_name=name)
            else:
                from azure.identity.aio import DefaultAzureCredential
                client = EventHubConsumerClient(
                    fully_qualified_namespace=f"{cfg['namespace']}.servicebus.windows.net",
                    eventhub_name=name, consumer_group=group, credential=DefaultAzureCredential())

            async def on_event(partition_context, event):
                if event is None:
                    return
                try:
                    body = event.body_as_json()
                    records = body if isinstance(body, list) else [body]
                    for rec in records:
                        await store_interaction(normalize_eventhub(rec))
                    await partition_context.update_checkpoint(event)
                except Exception as exc:
                    log.warning("Event Hub record failed: %s", exc)

            log.info("Event Hub poller connected to '%s'", name)
            async with client:
                await client.receive(on_event=on_event, starting_position="-1", max_wait_time=30)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("Event Hub poller error (retry in %ss): %s", IDLE_RECHECK_SECONDS, exc)
            await asyncio.sleep(IDLE_RECHECK_SECONDS)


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
                            if event.get("Operation") == "CopilotInteraction":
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


# ── Lifecycle ────────────────────────────────────────────────────────────────--

def start_pollers() -> None:
    if _tasks:
        return
    _tasks.append(asyncio.create_task(_eventhub_loop(), name="eventhub-poller"))
    _tasks.append(asyncio.create_task(_o365_loop(), name="o365-poller"))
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

"""
Unified Telemetry API — Epic 2.

Endpoints
  POST /telemetry/otlp/v1/traces   — OTLP/HTTP trace ingestion (JSON encoding)
  POST /telemetry/ingest           — generic ingest of a pre-built interaction
  GET  /telemetry/interactions     — unified, filterable interaction feed
  GET  /telemetry/tool-matrix      — tool / plugin utilization matrix
  GET  /telemetry/graph            — {nodes, links} for the 3D force-graph
  GET  /telemetry/integrations     — read integration config (secrets redacted)
  PUT  /telemetry/integrations/{kind}      — save integration config
  POST /telemetry/integrations/{kind}/test — validate a connection

Payload masking: prompt/completion text is redacted unless the caller passes
`reveal=true`. There is no auth layer in this platform yet, so the frontend
gates the toggle on the Security_Admin role; enforcing the role server-side is
a follow-up once authentication is wired in.
"""

from __future__ import annotations

import json
import logging
import re
from datetime import datetime
from typing import Any, Optional

from fastapi import APIRouter, Body, HTTPException, Query
from pydantic import BaseModel

from app.database import get_pg, get_neo4j
from app.events import event_bus
from app.services import neo4j_client
from app.services.telemetry_ingestion import (
    AgentType,
    ToolInvocation,
    TraceSpan,
    UnifiedAgentInteraction,
    normalize_otlp,
    _as_text,
)

log = logging.getLogger(__name__)
router = APIRouter(prefix="/telemetry", tags=["telemetry"])

REDACTED = "[REDACTED]"
INTEGRATION_KINDS = ("otlp", "o365", "appinsights")
# Config keys that must never be returned to the client.
_SECRET_FIELDS = {"client_secret", "certificate", "api_key"}


# ── Schema / persistence ──────────────────────────────────────────────────────

async def init_telemetry_tables() -> None:
    """Create the unified interaction store and integration config table."""
    pg = await get_pg()
    await pg.execute(
        """
        CREATE TABLE IF NOT EXISTS agent_interactions (
            interaction_id TEXT PRIMARY KEY,
            trace_id       TEXT,
            source         TEXT        NOT NULL,
            agent_name     TEXT        NOT NULL,
            agent_id       TEXT,
            "user"         TEXT,
            application    TEXT,
            operation      TEXT,
            model          TEXT,
            status         TEXT        NOT NULL DEFAULT 'ok',
            latency_ms     DOUBLE PRECISION,
            total_tokens   INTEGER,
            timestamp      TIMESTAMPTZ NOT NULL,
            payload        JSONB       NOT NULL DEFAULT '{}',
            ingested_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        CREATE INDEX IF NOT EXISTS idx_ai_source ON agent_interactions(source);
        CREATE INDEX IF NOT EXISTS idx_ai_agent  ON agent_interactions(agent_name);
        CREATE INDEX IF NOT EXISTS idx_ai_ts     ON agent_interactions(timestamp DESC);

        CREATE TABLE IF NOT EXISTS integration_config (
            kind       TEXT PRIMARY KEY,
            config     JSONB       NOT NULL DEFAULT '{}',
            enabled    BOOLEAN     NOT NULL DEFAULT FALSE,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
        );
        """
    )
    log.info("Telemetry tables ready")


async def store_interaction(interaction: UnifiedAgentInteraction, broadcast: bool = True) -> None:
    """
    Persist one interaction to Postgres + Neo4j and (optionally) broadcast over
    WebSocket. The SDK bridge sets broadcast=False so per-event aggregation does
    not flood the Overview live event stream.
    """
    pg = await get_pg()
    await pg.execute(
        """
        INSERT INTO agent_interactions
            (interaction_id, trace_id, source, agent_name, agent_id, "user",
             application, operation, model, status, latency_ms, total_tokens,
             timestamp, payload)
        VALUES ($1,$2,$3,$4,$5,$6,$7,$8,$9,$10,$11,$12,$13,$14)
        ON CONFLICT (interaction_id) DO UPDATE SET
            status       = EXCLUDED.status,
            latency_ms   = EXCLUDED.latency_ms,
            total_tokens = EXCLUDED.total_tokens,
            payload      = EXCLUDED.payload
        """,
        interaction.interaction_id,
        interaction.trace_id,
        interaction.source.value,
        interaction.agent_name,
        interaction.agent_id,
        interaction.user,
        interaction.application,
        interaction.operation,
        interaction.model,
        interaction.status,
        interaction.latency_ms,
        interaction.total_tokens,
        interaction.timestamp,
        json.loads(interaction.model_dump_json()),
    )

    neo4j = await get_neo4j()
    await neo4j_client.write_interaction(neo4j, interaction)

    if broadcast:
        # Shape this like the SDK events so the Live Event Stream renders it with an
        # agent + label + detail (it reads data.name / data.agent_id / data.metadata)
        # instead of a blank "agent_interaction" row.
        await event_bus.emit("agent_interaction", {
            "interaction_id": interaction.interaction_id,
            "agent_id": interaction.agent_id or interaction.agent_name,
            "agent_name": interaction.agent_name,
            "name": interaction.operation or interaction.agent_name,
            "source": interaction.source.value,
            "status": interaction.status,
            "timestamp": interaction.timestamp.isoformat(),
            "metadata": {k: v for k, v in {
                "source": interaction.source.value,
                "operation": interaction.operation,
                "model": interaction.model,
                "status": interaction.status,
                "user": interaction.user,
                "total_tokens": interaction.total_tokens,
                "latency_ms": interaction.latency_ms,
            }.items() if v is not None},
        })


# ── SDK bridge: aggregate /events into unified interactions ────────────────────

_EVENT_KIND = {
    "llm_call": "llm", "tool_call": "tool", "vector_db": "retrieval",
    "memory": "internal", "api_call": "tool", "network": "tool",
}


async def bridge_event(ev, event_id: str) -> None:
    """
    Fold one SDK event (POST /events) into a per-session UnifiedAgentInteraction
    tagged source='custom', so in-house instrumented agents show up in the
    Telemetry tab alongside Foundry / Studio / M365. Best-effort: callers wrap
    this so a failure never blocks event ingestion.

    Aggregation key is the session: one interaction per session, accreting spans
    (for the waterfall), tool invocations, and LLM prompt/completion/tokens.
    """
    pg = await get_pg()
    iid = f"sdk-{ev.session_id}"
    md = ev.metadata or {}

    row = await pg.fetchrow("SELECT payload FROM agent_interactions WHERE interaction_id = $1", iid)
    if row:
        ix = UnifiedAgentInteraction(**row["payload"])
    else:
        ix = UnifiedAgentInteraction(
            interaction_id=iid, trace_id=ev.session_id, source=AgentType.custom,
            agent_name=ev.agent_id, agent_id=ev.agent_id, timestamp=ev.timestamp,
            operation="session",
        )

    if ev.timestamp < ix.timestamp:
        ix.timestamp = ev.timestamp
    dur = md.get("duration_ms")
    dur = float(dur) if isinstance(dur, (int, float)) else None
    has_error = bool(md.get("error"))
    if has_error:
        ix.status = "error"

    ix.spans.append(TraceSpan(
        span_id=event_id, parent_span_id=ev.parent_id, name=ev.name,
        kind=_EVENT_KIND.get(ev.type, "internal"), start_time=ev.timestamp,
        duration_ms=dur, status="error" if has_error else "ok",
    ))

    if ev.type == "tool_call":
        ix.tools.append(ToolInvocation(
            name=ev.name, namespace=ev.name.split(".")[0] if "." in ev.name else None,
            arguments=_as_text(md.get("input")), result=_as_text(md.get("output")),
            status="error" if has_error else "ok", latency_ms=dur,
            error=_as_text(md.get("error")) if has_error else None, span_id=event_id,
        ))
    elif ev.type in ("api_call", "network"):
        ix.tools.append(ToolInvocation(
            name=ev.name, server=_as_text(md.get("host") or md.get("url")),
            status="error" if has_error else "ok", latency_ms=dur, span_id=event_id,
        ))
    elif ev.type == "llm_call":
        ix.model = md.get("model") or ix.model
        prompt = md.get("prompt") or md.get("input")
        completion = md.get("completion") or md.get("output")
        if prompt is not None:
            ix.prompt = _as_text(prompt)
        if completion is not None:
            ix.completion = _as_text(completion)
        usage = md.get("usage") or {}
        if usage:
            ix.prompt_tokens = (ix.prompt_tokens or 0) + int(usage.get("prompt_tokens", 0) or 0)
            ix.completion_tokens = (ix.completion_tokens or 0) + int(usage.get("completion_tokens", 0) or 0)
            ix.total_tokens = (ix.prompt_tokens or 0) + (ix.completion_tokens or 0)

    # Rough session latency = sum of known span durations.
    span_durs = [s.duration_ms for s in ix.spans if s.duration_ms]
    ix.latency_ms = round(sum(span_durs), 1) if span_durs else None

    await store_interaction(ix, broadcast=False)


def _mask(payload: dict[str, Any], reveal: bool) -> dict[str, Any]:
    """Redact prompt/completion (and tool args/results) unless reveal=True."""
    if reveal:
        return payload
    masked = dict(payload)
    if masked.get("prompt") is not None:
        masked["prompt"] = REDACTED
    if masked.get("completion") is not None:
        masked["completion"] = REDACTED
    masked["tools"] = [
        {**t, "arguments": REDACTED if t.get("arguments") else None,
              "result":    REDACTED if t.get("result") else None}
        for t in masked.get("tools", [])
    ]
    return masked


# ── Ingestion endpoints ────────────────────────────────────────────────────────

@router.post("/otlp/v1/traces", status_code=202)
async def ingest_otlp(
    payload: dict[str, Any] = Body(...),
    source: AgentType = Query(AgentType.custom, description="Tag agents from this exporter"),
):
    """
    OTLP/HTTP trace receiver (JSON encoding). Point an OpenTelemetry OTLP/HTTP
    exporter at this path. Returns the partial-success shape OTLP clients expect.
    """
    interactions = normalize_otlp(payload, default_source=source)
    for interaction in interactions:
        await store_interaction(interaction)
    return {"partialSuccess": {}, "accepted": len(interactions)}


@router.post("/ingest", status_code=201)
async def ingest_interaction(interaction: UnifiedAgentInteraction):
    """Ingest a single pre-normalized interaction (used by tests and tooling)."""
    await store_interaction(interaction)
    return {"interaction_id": interaction.interaction_id}


# ── Copilot Studio cross-feed de-duplication ─────────────────────────────────────
# A Copilot Studio turn is captured by BOTH the O365 audit (source=m365, grounding/
# DLP) and App Insights (source=studio, prompt/response/latency). They share no key,
# so this is a best-effort heuristic merge: same canonical agent + same user, with
# timestamps within tolerance, paired nearest-in-time and each row used once. It runs
# at READ time only — the underlying rows are never mutated, so the tolerance is safe
# to tune and the merge is reversible (dedupe=false returns the raw feeds).

_STUDIO_MERGE_TOLERANCE_S = 120
_GUID_RE = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)


def _user_guid(payload: dict[str, Any]) -> Optional[str]:
    """Entra object id for cross-feed user matching: the audit feed carries it as
    UserKey; the studio feed embeds it in 'pva-studio<guid>'."""
    raw = payload.get("raw") or {}
    for cand in (raw.get("UserKey"), payload.get("user"), raw.get("UserId")):
        if isinstance(cand, str):
            m = _GUID_RE.search(cand)
            if m:
                return m.group(0).lower()
    return None


def _payload_ts(payload: dict[str, Any]) -> Optional[datetime]:
    v = payload.get("timestamp")
    if isinstance(v, str):
        try:
            return datetime.fromisoformat(v.replace("Z", "+00:00"))
        except ValueError:
            return None
    return None


def _merge_studio_pair(studio: dict[str, Any], audit: dict[str, Any]) -> dict[str, Any]:
    """Combine an App Insights (content-rich) and an O365 audit (governance-rich)
    payload for the same turn: studio wins on content, audit contributes grounding,
    plugins and any error/jailbreak verdict. Both raw payloads are retained."""
    merged = dict(studio)
    for f in ("prompt", "completion", "model", "latency_ms",
              "prompt_tokens", "completion_tokens", "total_tokens"):
        if merged.get(f) in (None, "") and audit.get(f) not in (None, ""):
            merged[f] = audit[f]
    audit_res = audit.get("accessed_resources") or []
    if audit_res:
        merged["accessed_resources"] = (merged.get("accessed_resources") or []) + audit_res
    seen = {t.get("name") for t in (merged.get("tools") or [])}
    merged["tools"] = (merged.get("tools") or []) + [
        t for t in (audit.get("tools") or []) if t.get("name") not in seen
    ]
    if audit.get("status") == "error":
        merged["status"] = "error"
        merged["error"] = merged.get("error") or audit.get("error")
    merged["merged_sources"] = ["studio", "m365"]
    merged["raw"] = {"studio": studio.get("raw"), "m365": audit.get("raw")}
    return merged


def _merge_copilot_studio_dupes(payloads: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Collapse the same Copilot Studio turn captured by both feeds. Non-Studio rows
    (and feeds present on only one side) pass through unchanged."""
    studio, audit, result = [], [], []
    for p in payloads:
        aid = p.get("agent_id") or ""
        if isinstance(aid, str) and aid.startswith("copilot-studio:") and p.get("source") in ("studio", "m365"):
            (studio if p.get("source") == "studio" else audit).append(p)
        else:
            result.append(p)

    used: set[int] = set()
    for s in studio:
        st, key = _payload_ts(s), (s.get("agent_id"), _user_guid(s))
        best, best_dt = None, None
        for i, a in enumerate(audit):
            if i in used or (a.get("agent_id"), _user_guid(a)) != key:
                continue
            at = _payload_ts(a)
            if st is None or at is None:
                continue
            dt = abs((st - at).total_seconds())
            if dt <= _STUDIO_MERGE_TOLERANCE_S and (best_dt is None or dt < best_dt):
                best, best_dt = i, dt
        if best is not None:
            used.add(best)
            result.append(_merge_studio_pair(s, audit[best]))
        else:
            result.append(s)
    result.extend(a for i, a in enumerate(audit) if i not in used)
    result.sort(key=lambda p: p.get("timestamp") or "", reverse=True)
    return result


# ── Query endpoints ──────────────────────────────────────────────────────────--

@router.get("/interactions")
async def list_interactions(
    source:     Optional[AgentType] = Query(None, description="Filter by agent type"),
    agent_name: Optional[str] = Query(None),
    status:     Optional[str] = Query(None),
    reveal:     bool = Query(False, description="Reveal prompt/completion (Security_Admin only)"),
    dedupe:     bool = Query(True, description="Merge the same Copilot Studio turn captured by both the audit (m365) and App Insights (studio) feeds"),
    limit:      int = Query(100, le=1000),
):
    """Unified, filterable interaction feed. Powers the Telemetry dashboard."""
    pg = await get_pg()
    filters, params = [], []
    if source:
        params.append(source.value); filters.append(f"source = ${len(params)}")
    if agent_name:
        params.append(agent_name);   filters.append(f"agent_name = ${len(params)}")
    if status:
        params.append(status);       filters.append(f"status = ${len(params)}")
    params.append(limit)
    where = f"WHERE {' AND '.join(filters)}" if filters else ""

    rows = await pg.fetch(
        f"SELECT payload FROM agent_interactions {where} ORDER BY timestamp DESC LIMIT ${len(params)}",
        *params,
    )
    payloads = [r["payload"] for r in rows]
    if dedupe:
        payloads = _merge_copilot_studio_dupes(payloads)
    interactions = [_mask(p, reveal) for p in payloads]
    return {"count": len(interactions), "reveal": reveal, "interactions": interactions}


@router.get("/agents")
async def list_agents():
    """Distinct (source, agent_name) pairs for the Unified Agent Filter dropdown."""
    pg = await get_pg()
    rows = await pg.fetch(
        """
        SELECT source, agent_name, COUNT(*) AS count
        FROM agent_interactions
        GROUP BY source, agent_name
        ORDER BY count DESC
        """
    )
    return {"agents": [dict(r) for r in rows]}


@router.get("/tool-matrix")
async def tool_matrix(source: Optional[AgentType] = Query(None)):
    """
    Tool / Plugin Utilization Matrix: which external APIs / MCP servers fire,
    cross-referenced by call volume, failures, and average latency.
    """
    pg = await get_pg()
    where = "WHERE source = $1" if source else ""
    params = [source.value] if source else []
    rows = await pg.fetch(
        f"SELECT payload FROM agent_interactions {where} ORDER BY timestamp DESC LIMIT 2000",
        *params,
    )

    matrix: dict[str, dict[str, Any]] = {}
    for r in rows:
        for tool in (r["payload"].get("tools") or []):
            name = tool.get("name", "unknown")
            cell = matrix.setdefault(name, {
                "tool": name, "server": tool.get("server"),
                "calls": 0, "failures": 0, "total_latency": 0.0, "latency_samples": 0,
            })
            cell["calls"] += 1
            if tool.get("status") == "error":
                cell["failures"] += 1
            if isinstance(tool.get("latency_ms"), (int, float)):
                cell["total_latency"] += tool["latency_ms"]
                cell["latency_samples"] += 1

    result = []
    for cell in matrix.values():
        samples = cell.pop("latency_samples")
        total   = cell.pop("total_latency")
        cell["avg_latency_ms"] = round(total / samples, 1) if samples else None
        cell["failure_rate"]   = round(cell["failures"] / cell["calls"], 3) if cell["calls"] else 0
        result.append(cell)
    result.sort(key=lambda c: c["calls"], reverse=True)
    return {"tools": result}


@router.get("/interactions/{interaction_id}")
async def get_interaction(interaction_id: str, reveal: bool = Query(False)):
    """Full interaction incl. span tree for the Trace Inspector waterfall."""
    pg = await get_pg()
    row = await pg.fetchrow(
        "SELECT payload FROM agent_interactions WHERE interaction_id = $1", interaction_id
    )
    if not row:
        raise HTTPException(404, detail="Interaction not found")
    return _mask(row["payload"], reveal)


@router.get("/graph")
async def telemetry_graph(limit: int = Query(500, le=2000)):
    """`{nodes, links}` constellation payload for react-force-graph-3d."""
    neo4j = await get_neo4j()
    return await neo4j_client.fetch_force_graph(neo4j, limit=limit)


# ── Integration configuration ────────────────────────────────────────────────--

class IntegrationConfig(BaseModel):
    enabled: bool = False
    config:  dict[str, Any] = {}


def _redact_config(cfg: dict[str, Any]) -> dict[str, Any]:
    return {k: (REDACTED if k in _SECRET_FIELDS and v else v) for k, v in cfg.items()}


async def _merge_stored_secrets(kind: str, cfg: dict[str, Any]) -> dict[str, Any]:
    """
    Resolve a client-supplied config against what's stored: secret fields the
    client left as the redacted placeholder (or blank) fall back to the stored
    value so callers never need to re-enter a write-only secret to save or test.
    """
    pg = await get_pg()
    stored = await pg.fetchval("SELECT config FROM integration_config WHERE kind = $1", kind) or {}
    merged = dict(stored)
    for k, v in cfg.items():
        if k in _SECRET_FIELDS and v in (REDACTED, "", None):
            continue  # keep the stored secret
        merged[k] = v
    return merged


@router.get("/integrations")
async def get_integrations():
    """Return all integration configs with secret fields redacted."""
    pg = await get_pg()
    rows = await pg.fetch("SELECT kind, config, enabled FROM integration_config")
    by_kind = {r["kind"]: {"enabled": r["enabled"], "config": _redact_config(r["config"])} for r in rows}
    return {kind: by_kind.get(kind, {"enabled": False, "config": {}}) for kind in INTEGRATION_KINDS}


@router.put("/integrations/{kind}")
async def save_integration(kind: str, body: IntegrationConfig):
    """Upsert an integration config. Redacted secret fields are not overwritten."""
    if kind not in INTEGRATION_KINDS:
        raise HTTPException(400, detail=f"Unknown integration '{kind}'")
    merged = await _merge_stored_secrets(kind, body.config)
    pg = await get_pg()
    await pg.execute(
        """
        INSERT INTO integration_config (kind, config, enabled, updated_at)
        VALUES ($1, $2, $3, NOW())
        ON CONFLICT (kind) DO UPDATE SET config = $2, enabled = $3, updated_at = NOW()
        """,
        kind, merged, body.enabled,   # asyncpg JSONB codec encodes the dict
    )
    return {"kind": kind, "enabled": body.enabled, "config": _redact_config(merged)}


@router.post("/integrations/{kind}/test")
async def test_integration(kind: str, body: IntegrationConfig = Body(default=IntegrationConfig())):
    """
    Validate a connection. Uses the posted config if provided, otherwise the
    stored one. Returns {ok, detail}. Heavy SDKs are imported lazily so the app
    runs without msal installed until an integration is used.
    """
    if kind not in INTEGRATION_KINDS:
        raise HTTPException(400, detail=f"Unknown integration '{kind}'")

    # Resolve redacted/blank secret fields against the stored config so the test
    # uses the real write-only secret even when the form only echoed "[REDACTED]".
    cfg = await _merge_stored_secrets(kind, dict(body.config))

    try:
        if kind == "otlp":
            return {"ok": True, "detail": "OTLP/HTTP listener is live at POST /telemetry/otlp/v1/traces"}
        if kind == "o365":
            return await _test_o365(cfg)
        if kind == "appinsights":
            return await _test_appinsights(cfg)
    except Exception as exc:
        log.warning("Integration test failed (%s): %s", kind, exc)
        return {"ok": False, "detail": str(exc)}


async def _test_o365(cfg: dict[str, Any]) -> dict[str, Any]:
    import httpx  # already a dependency
    tenant = cfg["tenant_id"]
    client_id = cfg["client_id"]
    secret = cfg.get("client_secret")
    token_url = f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token"
    async with httpx.AsyncClient(timeout=15) as http:
        resp = await http.post(token_url, data={
            "grant_type": "client_credentials",
            "client_id": client_id,
            "client_secret": secret,
            "scope": "https://manage.office.com/.default",
        })
        if resp.status_code != 200:
            return {"ok": False, "detail": f"Token request failed: {resp.status_code} {resp.text[:200]}"}

        detail = "Acquired O365 Management API token via client credentials"

        # When Graph enrichment is on, also confirm the Graph token (which needs
        # the separate AiEnterpriseInteraction.Read.All app role + admin consent).
        if cfg.get("graph_enrichment"):
            graph_resp = await http.post(token_url, data={
                "grant_type": "client_credentials",
                "client_id": client_id,
                "client_secret": secret,
                "scope": "https://graph.microsoft.com/.default",
            })
            if graph_resp.status_code != 200:
                return {"ok": False, "detail": (
                    "O365 token OK, but Graph token failed: "
                    f"{graph_resp.status_code} {graph_resp.text[:200]}")}
            detail += "; Graph enrichment token acquired (verify AiEnterpriseInteraction.Read.All is consented)"
    return {"ok": True, "detail": detail}


async def _test_appinsights(cfg: dict[str, Any]) -> dict[str, Any]:
    """
    Validate the Application Insights query API by resolving auth (x-api-key or
    Entra ID bearer) and running a trivial KQL (`print`). Surfaces the PRD's
    403 / 429 cases with actionable detail.
    """
    import httpx  # already a dependency
    from app.services.pollers import _appinsights_headers, APPINSIGHTS_QUERY_URL

    app_id = cfg.get("app_id")
    if not app_id:
        return {"ok": False, "detail": "Application ID is required"}

    async with httpx.AsyncClient(timeout=20) as http:
        try:
            headers = await _appinsights_headers(http, cfg)
        except Exception as exc:
            return {"ok": False, "detail": f"Auth failed: {exc}"}

        resp = await http.post(
            APPINSIGHTS_QUERY_URL.format(app_id=app_id),
            json={"query": "print ok = 1"}, headers=headers,
        )
        if resp.status_code == 200:
            method = cfg.get("auth_method") or ("api_key" if cfg.get("api_key") else "entra")
            mode = "x-api-key" if method == "api_key" else "Entra ID bearer token"
            return {"ok": True, "detail": f"Connected to Application Insights app {app_id} (auth: {mode})"}
        if resp.status_code == 403:
            return {"ok": False, "detail": ("403 Unauthorized — check the API key, or grant the app "
                                            "the 'Reader' role on the App Insights resource")}
        if resp.status_code == 429:
            return {"ok": False, "detail": "429 Rate limited — try again shortly"}
        return {"ok": False, "detail": f"Query failed: {resp.status_code} {resp.text[:200]}"}

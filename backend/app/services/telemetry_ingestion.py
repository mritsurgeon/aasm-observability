"""
Unified Copilot Telemetry — normalization engine + persistence.

Three disparate sources feed the AASM telemetry pipeline:

  1. OTLP traces        — Custom / Azure AI Foundry agents export OpenTelemetry
                          spans (gen_ai.* semantic conventions) via OTLP/HTTP.
  2. Azure Event Hub    — Copilot Studio publishes Application Insights records.
  3. O365 Activity API  — Microsoft 365 Copilot emits CopilotInteraction audit
                          events (via the Office 365 Management Activity API).

Each has a completely different schema. This module maps all of them onto a
single :class:`UnifiedAgentInteraction` Pydantic model so the rest of the
platform (UI filters, waterfall, grounding audit) works against one shape.

The normalizers are intentionally pure functions — given a raw payload they
return model instances and never touch the database — so they can be unit
tested in isolation (see backend/tests/test_telemetry_normalization.py).
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Optional

from pydantic import BaseModel, Field

log = logging.getLogger(__name__)


# ── Source taxonomy ─────────────────────────────────────────────────────────────

class AgentType(str, Enum):
    """Where an interaction originated. Drives the Unified Agent Filter UI."""
    foundry = "foundry"   # Azure AI Foundry / custom OTel agents tagged as foundry
    studio  = "studio"    # Copilot Studio (Application Insights via Event Hub)
    custom  = "custom"    # Bespoke agents exporting raw OTLP
    m365    = "m365"      # Microsoft 365 Copilot (O365 Management Activity API)


# ── Unified model ───────────────────────────────────────────────────────────────

class ToolInvocation(BaseModel):
    """A single tool / plugin / MCP-server call made during an interaction."""
    name:           str
    namespace:      Optional[str] = None
    server:         Optional[str] = None      # MCP server or external API host
    arguments:      Optional[str] = None
    result:         Optional[str] = None
    status:         str = "ok"                 # "ok" | "error"
    latency_ms:     Optional[float] = None
    error:          Optional[str] = None
    span_id:        Optional[str] = None
    parent_span_id: Optional[str] = None


class AccessedResource(BaseModel):
    """A data resource grounded into an M365 Copilot response (DLP audit)."""
    name:              Optional[str] = None
    type:              Optional[str] = None    # SharePoint, OneDrive, Email, Teams…
    id:                Optional[str] = None
    url:               Optional[str] = None
    sensitivity_label: Optional[str] = None
    action:            Optional[str] = None


class TraceSpan(BaseModel):
    """A node in the OTel trace tree, used to render the waterfall view."""
    span_id:        str
    parent_span_id: Optional[str] = None
    name:           str
    kind:           str = "internal"           # agent|llm|tool|retrieval|internal
    start_time:     datetime
    end_time:       Optional[datetime] = None
    duration_ms:    Optional[float] = None
    status:         str = "ok"
    attributes:     dict[str, Any] = Field(default_factory=dict)


class UnifiedAgentInteraction(BaseModel):
    """The single normalized shape every telemetry source maps onto."""
    interaction_id: str = Field(default_factory=lambda: str(uuid.uuid4()))
    trace_id:       Optional[str] = None
    parent_id:      Optional[str] = None
    source:         AgentType
    agent_name:     str
    agent_id:       Optional[str] = None
    timestamp:      datetime = Field(default_factory=lambda: datetime.now(timezone.utc))

    user:           Optional[str] = None       # M365: the acting user
    application:    Optional[str] = None        # host app (Teams, Word, Studio bot…)
    operation:      Optional[str] = None        # e.g. CopilotInteraction, chat.completions

    prompt:         Optional[str] = None
    completion:     Optional[str] = None
    model:          Optional[str] = None
    prompt_tokens:     Optional[int] = None
    completion_tokens: Optional[int] = None
    total_tokens:      Optional[int] = None

    latency_ms:     Optional[float] = None
    status:         str = "ok"                  # "ok" | "error"
    error:          Optional[str] = None

    tools:              list[ToolInvocation] = Field(default_factory=list)
    accessed_resources: list[AccessedResource] = Field(default_factory=list)
    spans:              list[TraceSpan] = Field(default_factory=list)

    raw:            dict[str, Any] = Field(default_factory=dict, repr=False)


# ── OTLP attribute helpers ──────────────────────────────────────────────────────

def _otlp_value(v: dict[str, Any]) -> Any:
    """Unwrap a single OTLP AnyValue ({"stringValue": "x"} → "x")."""
    if not isinstance(v, dict):
        return v
    if "stringValue" in v:  return v["stringValue"]
    if "intValue" in v:     return int(v["intValue"])
    if "doubleValue" in v:  return v["doubleValue"]
    if "boolValue" in v:    return v["boolValue"]
    if "arrayValue" in v:
        return [_otlp_value(x) for x in v["arrayValue"].get("values", [])]
    if "kvlistValue" in v:
        return _otlp_attrs(v["kvlistValue"].get("values", []))
    return v.get("stringValue")


def _otlp_attrs(attributes: list[dict]) -> dict[str, Any]:
    """OTLP attribute list → flat dict. [{"key": k, "value": {...}}, …]."""
    out: dict[str, Any] = {}
    for attr in attributes or []:
        key = attr.get("key")
        if key is not None:
            out[key] = _otlp_value(attr.get("value", {}))
    return out


def _nano_to_dt(nano: Any) -> Optional[datetime]:
    """OTLP unix-nanosecond string/int → aware datetime."""
    if nano in (None, "", 0, "0"):
        return None
    try:
        return datetime.fromtimestamp(int(nano) / 1e9, tz=timezone.utc)
    except (ValueError, TypeError, OverflowError):
        return None


def _span_kind(name: str, attrs: dict[str, Any]) -> str:
    """Classify an OTel span for the waterfall using gen_ai conventions."""
    op = str(attrs.get("gen_ai.operation.name", "")).lower()
    if attrs.get("gen_ai.tool.name") or op in ("execute_tool", "tool"):
        return "tool"
    if attrs.get("gen_ai.request.model") or op in ("chat", "text_completion", "generate_content"):
        return "llm"
    if "retriev" in name.lower() or "embedding" in op:
        return "retrieval"
    if attrs.get("gen_ai.agent.name") or "agent" in name.lower():
        return "agent"
    return "internal"


# ── Normalizer: OTLP traces ──────────────────────────────────────────────────────

def normalize_otlp(payload: dict[str, Any], default_source: AgentType = AgentType.custom) -> list[UnifiedAgentInteraction]:
    """
    Map an OTLP/HTTP ExportTraceServiceRequest (JSON encoding) to interactions.

    Spans are grouped by trace_id; the root span (no parent within the trace, or
    an explicit agent/llm span) supplies the top-level prompt/completion/model,
    and tool spans become :class:`ToolInvocation` rows. All spans are retained
    on `.spans` for the waterfall.
    """
    interactions: list[UnifiedAgentInteraction] = []

    for resource_span in payload.get("resourceSpans", []):
        resource_attrs = _otlp_attrs(
            resource_span.get("resource", {}).get("attributes", [])
        )
        service_name = resource_attrs.get("service.name", "unknown-agent")

        # Collect every span in this resource, grouped by trace.
        by_trace: dict[str, list[dict]] = {}
        for scope_span in resource_span.get("scopeSpans", []):
            for span in scope_span.get("spans", []):
                tid = span.get("traceId", str(uuid.uuid4()))
                by_trace.setdefault(tid, []).append(span)

        for trace_id, spans in by_trace.items():
            parsed: list[tuple[dict, dict[str, Any]]] = [
                (s, _otlp_attrs(s.get("attributes", []))) for s in spans
            ]
            span_ids = {s.get("spanId") for s, _ in parsed}

            trace_spans: list[TraceSpan] = []
            tools: list[ToolInvocation] = []
            root: Optional[tuple[dict, dict[str, Any]]] = None

            for span, attrs in parsed:
                start = _nano_to_dt(span.get("startTimeUnixNano"))
                end   = _nano_to_dt(span.get("endTimeUnixNano"))
                dur   = ((end - start).total_seconds() * 1000.0) if (start and end) else None
                kind  = _span_kind(span.get("name", ""), attrs)
                status_code = (span.get("status") or {}).get("code")
                status = "error" if status_code in (2, "STATUS_CODE_ERROR") else "ok"

                trace_spans.append(TraceSpan(
                    span_id=span.get("spanId", str(uuid.uuid4())),
                    parent_span_id=span.get("parentSpanId") or None,
                    name=span.get("name", "span"),
                    kind=kind,
                    start_time=start or datetime.now(timezone.utc),
                    end_time=end,
                    duration_ms=dur,
                    status=status,
                    attributes=attrs,
                ))

                if kind == "tool":
                    tools.append(ToolInvocation(
                        name=str(attrs.get("gen_ai.tool.name") or span.get("name", "tool")),
                        server=attrs.get("server.address") or attrs.get("peer.service"),
                        arguments=_as_text(attrs.get("gen_ai.tool.call.arguments")
                                            or attrs.get("gen_ai.tool.input")),
                        result=_as_text(attrs.get("gen_ai.tool.call.result")
                                        or attrs.get("gen_ai.tool.output")),
                        status=status,
                        latency_ms=dur,
                        error=(span.get("status") or {}).get("message") if status == "error" else None,
                        span_id=span.get("spanId"),
                        parent_span_id=span.get("parentSpanId") or None,
                    ))

                # Root candidate: no parent, or parent outside this trace, or an llm/agent span.
                parent = span.get("parentSpanId")
                is_root = (not parent) or (parent not in span_ids)
                if root is None and (is_root or kind in ("agent", "llm")):
                    root = (span, attrs)

            if root is None and parsed:
                root = parsed[0]

            r_span, r_attrs = root
            r_start = _nano_to_dt(r_span.get("startTimeUnixNano"))
            r_end   = _nano_to_dt(r_span.get("endTimeUnixNano"))
            r_dur   = ((r_end - r_start).total_seconds() * 1000.0) if (r_start and r_end) else None
            r_status = "error" if (r_span.get("status") or {}).get("code") in (2, "STATUS_CODE_ERROR") else "ok"

            usage_prompt = r_attrs.get("gen_ai.usage.input_tokens") or r_attrs.get("gen_ai.usage.prompt_tokens")
            usage_completion = r_attrs.get("gen_ai.usage.output_tokens") or r_attrs.get("gen_ai.usage.completion_tokens")

            interactions.append(UnifiedAgentInteraction(
                interaction_id=f"otlp-{trace_id}",
                trace_id=trace_id,
                source=default_source,
                agent_name=str(r_attrs.get("gen_ai.agent.name") or service_name),
                agent_id=r_attrs.get("gen_ai.agent.id") or service_name,
                timestamp=r_start or datetime.now(timezone.utc),
                application=resource_attrs.get("service.namespace"),
                operation=r_attrs.get("gen_ai.operation.name") or r_span.get("name"),
                prompt=_as_text(r_attrs.get("gen_ai.prompt") or r_attrs.get("gen_ai.input.messages")),
                completion=_as_text(r_attrs.get("gen_ai.completion") or r_attrs.get("gen_ai.output.messages")),
                model=r_attrs.get("gen_ai.request.model") or r_attrs.get("gen_ai.response.model"),
                prompt_tokens=int(usage_prompt) if usage_prompt is not None else None,
                completion_tokens=int(usage_completion) if usage_completion is not None else None,
                total_tokens=(int(usage_prompt) + int(usage_completion))
                             if (usage_prompt is not None and usage_completion is not None) else None,
                latency_ms=r_dur,
                status=r_status,
                error=(r_span.get("status") or {}).get("message") if r_status == "error" else None,
                tools=tools,
                spans=sorted(trace_spans, key=lambda s: s.start_time),
                raw={"resourceAttributes": resource_attrs},
            ))

    return interactions


# ── Copilot Studio identity unification ───────────────────────────────────────────
# A Copilot Studio bot surfaces through TWO feeds: the O365 audit (source=m365,
# AppIdentity like 'Copilot.Studio.Default-<tenant>-<env>_SalesAgent') and App
# Insights (source=studio, agent_name/BotName='SalesAgent'). Canonicalize both
# onto one agent identity so they collapse to a single agent in the graph and the
# Unified Agent Filter, while each interaction keeps its own `source` badge.

_COPILOT_STUDIO_PREFIX = "Copilot.Studio."


def copilot_studio_bot_name(app_identity: Optional[str]) -> Optional[str]:
    """
    Extract the bot name from a Copilot Studio AppIdentity, e.g.
    'Copilot.Studio.Default-<tenant>-<env>_SalesAgent' -> 'SalesAgent'.
    Returns None when the identity isn't a Copilot Studio one. The bot name is
    the trailing '_'-delimited segment (the schema name in the audit feed).
    """
    if not app_identity or not app_identity.startswith(_COPILOT_STUDIO_PREFIX):
        return None
    name = app_identity.rsplit("_", 1)[-1].strip()
    return name or None


def copilot_studio_agent_id(bot_name: str) -> str:
    """
    Canonical agent key shared by both feeds for the same Studio bot, so the
    graph (keyed on agent_id) and the agent list collapse them to one agent.
    Case-insensitive on the name to absorb display/schema casing differences.
    """
    return f"copilot-studio:{bot_name.strip().lower()}"


# ── Normalizer: Azure Application Insights (KQL REST API) ─────────────────────────

def normalize_app_insights(
    record: dict[str, Any],
    source: AgentType = AgentType.foundry,
) -> UnifiedAgentInteraction:
    """
    Map one Application Insights KQL result row to a UnifiedAgentInteraction.

    Unlike the Event Hub feed (raw App Insights records with a nested
    ``customDimensions`` blob), this consumes rows produced by *our own* KQL
    queries, which ``project`` a canonical, flat set of columns (prompt,
    completion, model, prompt_tokens, …). The contract is the column names:
    edit the KQL freely as long as it keeps emitting these names. A nested
    ``customDimensions`` (str or dict) is still flattened as a fallback so
    ad-hoc queries keep working.

    ``source`` tags the row as Azure AI Foundry (default) or Copilot Studio so
    it lands under the right Unified Agent Filter.
    """
    dims = record.get("customDimensions") or {}
    if isinstance(dims, str):
        try:
            dims = json.loads(dims)
        except (json.JSONDecodeError, TypeError):
            dims = {}
    if not isinstance(dims, dict):
        dims = {}

    def pick(*keys: str) -> Optional[Any]:
        for k in keys:
            if k in record and record[k] not in (None, ""):
                return record[k]
            if k in dims and dims[k] not in (None, ""):
                return dims[k]
        return None

    ts_raw = pick("timestamp", "time", "TimeGenerated") or datetime.now(timezone.utc).isoformat()

    success = pick("success", "Success")
    err = _as_text(pick("error", "errorMessage", "ResultDescription", "exception"))
    status = "ok"
    if (success is not None and str(success).lower() in ("false", "0")) or err:
        status = "error"

    duration = pick("duration_ms", "durationMs", "duration", "DurationMs")
    latency_ms: Optional[float] = None
    if duration not in (None, ""):
        try:
            latency_ms = float(duration)
        except (TypeError, ValueError):
            latency_ms = None

    prompt_tokens = _as_int(pick("prompt_tokens", "promptTokens", "gen_ai.usage.input_tokens"))
    completion_tokens = _as_int(pick("completion_tokens", "completionTokens", "gen_ai.usage.output_tokens"))
    total_tokens = _as_int(pick("total_tokens", "totalTokens"))
    if total_tokens is None and (prompt_tokens is not None or completion_tokens is not None):
        total_tokens = (prompt_tokens or 0) + (completion_tokens or 0)

    row_id = pick("id", "itemId", "interaction_id", "operation_Id", "session_id") or uuid.uuid4()
    default_agent = "azure-ai-foundry-agent" if source == AgentType.foundry else "copilot-studio-bot"
    agent_name = str(pick("agent_name", "AgentName", "BotName", "name", "cloud_RoleName") or default_agent)
    # Copilot Studio bots get a shared canonical agent_id so this feed collapses
    # with the O365 audit (m365) feed onto one agent; Foundry keeps its native id.
    if source == AgentType.studio:
        agent_id = copilot_studio_agent_id(agent_name)
    else:
        agent_id = _as_text(pick("agent_id", "AgentId", "BotId", "SchemaId"))

    return UnifiedAgentInteraction(
        interaction_id=f"appinsights-{source.value}-{row_id}",
        trace_id=_as_text(pick("operation_Id", "session_id", "trace_id", "ConversationId")),
        parent_id=_as_text(pick("operation_ParentId", "parent_id")),
        source=source,
        agent_name=agent_name,
        agent_id=agent_id,
        timestamp=_parse_dt(ts_raw),
        user=_as_text(pick("user", "UserId", "user_Id", "AuthenticatedUserId")),
        application=_as_text(pick("application", "ChannelId", "AppName", "cloud_RoleName")),
        operation=str(pick("operation", "operation_Name", "OperationName", "EventName", "name") or "AgentRun"),
        prompt=_flatten_gen_ai_messages(pick("prompt", "Prompt", "input", "UserMessage", "Question")),
        completion=_flatten_gen_ai_messages(pick("completion", "Response", "output", "BotMessage", "Answer")),
        model=_as_text(pick("model", "Model", "DeploymentName", "gen_ai.request.model")),
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        latency_ms=latency_ms,
        status=status,
        error=err if status == "error" else None,
        raw=record,
    )


def _foundry_span_kind(op: Optional[str], span_type: Optional[str], tool: Optional[str]) -> str:
    """Classify a Foundry dependency span for the waterfall (gen_ai conventions)."""
    op = (op or "").lower()
    if tool or "tool" in op:
        return "tool"
    if op in ("chat", "text_completion", "generate_content"):
        return "llm"
    if "embed" in op or "retriev" in op:
        return "retrieval"
    if op == "invoke_agent" or (span_type or "").lower() == "agent":
        return "agent"
    return "internal"


def normalize_app_insights_foundry(rows: list[dict[str, Any]]) -> list[UnifiedAgentInteraction]:
    """
    Group Azure AI Foundry dependency-span rows (one per span, from FOUNDRY_KQL)
    into one :class:`UnifiedAgentInteraction` per ``operation_Id`` — retaining the
    full span tree on ``.spans`` so the Trace Inspector renders a waterfall, just
    like :func:`normalize_otlp`. The root span (``invoke_agent``, or whichever
    span's parent is outside the trace) supplies the top-level prompt/completion/
    model/latency; tool spans become :class:`ToolInvocation` rows.
    """
    groups: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(_as_text(r.get("operation_Id")) or str(uuid.uuid4()), []).append(r)

    interactions: list[UnifiedAgentInteraction] = []
    for op_id, spans in groups.items():
        ids = {_as_text(s.get("id")) for s in spans}
        trace_spans: list[TraceSpan] = []
        tools: list[ToolInvocation] = []
        root: Optional[dict[str, Any]] = None

        for s in spans:
            kind = _foundry_span_kind(s.get("op"), s.get("span_type"), s.get("tool"))
            st = "error" if str(s.get("success")).lower() in ("false", "0") else "ok"
            dur = None
            if s.get("duration") not in (None, ""):
                try:
                    dur = float(s["duration"])
                except (TypeError, ValueError):
                    dur = None
            trace_spans.append(TraceSpan(
                span_id=_as_text(s.get("id")) or str(uuid.uuid4()),
                parent_span_id=_as_text(s.get("operation_ParentId")) or None,
                name=_as_text(s.get("name")) or kind,
                kind=kind,
                start_time=_parse_dt(s.get("timestamp")),
                duration_ms=dur,
                status=st,
            ))
            if kind == "tool":
                tools.append(ToolInvocation(
                    name=str(s.get("tool") or s.get("name") or "tool"),
                    status=st, latency_ms=dur, span_id=_as_text(s.get("id")),
                    parent_span_id=_as_text(s.get("operation_ParentId")) or None,
                ))
            parent = _as_text(s.get("operation_ParentId"))
            is_root = (not parent) or (parent not in ids)
            if is_root and (root is None or str(s.get("op")).lower() == "invoke_agent"):
                root = s

        if root is None:
            root = spans[0]

        def field(key: str) -> Any:
            if root.get(key) not in (None, ""):
                return root[key]
            for s in spans:
                if s.get(key) not in (None, ""):
                    return s[key]
            return None

        pt = max((_as_int(s.get("prompt_tokens")) or 0) for s in spans)
        ct = max((_as_int(s.get("completion_tokens")) or 0) for s in spans)
        status = "error" if any(str(s.get("success")).lower() in ("false", "0") for s in spans) else "ok"
        root_dur = None
        if root.get("duration") not in (None, ""):
            try:
                root_dur = float(root["duration"])
            except (TypeError, ValueError):
                root_dur = None

        interactions.append(UnifiedAgentInteraction(
            interaction_id=f"appinsights-foundry-{op_id}",
            trace_id=op_id,
            source=AgentType.foundry,
            agent_name=str(field("agent_name") or "azure-ai-foundry-agent"),
            agent_id=_as_text(field("agent_id")),
            timestamp=_parse_dt(field("timestamp")),
            operation=str(field("op") or "invoke_agent"),
            prompt=_flatten_gen_ai_messages(field("input_messages")),
            completion=_flatten_gen_ai_messages(field("output_messages")),
            model=_as_text(field("model")),
            prompt_tokens=pt or None,
            completion_tokens=ct or None,
            total_tokens=(pt + ct) or None,
            latency_ms=root_dur,
            status=status,
            tools=tools,
            spans=sorted(trace_spans, key=lambda x: x.start_time),
            raw={"operation_Id": op_id, "span_count": len(spans)},
        ))
    return interactions


# ── Normalizer: O365 Management Activity API (M365 Copilot) ───────────────────────

def normalize_purview(event: dict[str, Any]) -> UnifiedAgentInteraction:
    """
    Map an Office 365 Management Activity API `CopilotInteraction` audit event to
    a UnifiedAgentInteraction. The grounding data (which documents/emails the
    response was built from) lives under `CopilotEventData.AccessedResources`.
    """
    copilot = event.get("CopilotEventData") or {}

    resources: list[AccessedResource] = []
    for r in copilot.get("AccessedResources", []) or []:
        resources.append(AccessedResource(
            name=r.get("Name") or r.get("FileName"),
            type=r.get("Type") or r.get("ResourceType"),
            id=r.get("id") or r.get("Id") or r.get("DocId"),
            url=r.get("SiteUrl") or r.get("FileUrl") or r.get("Url"),
            sensitivity_label=r.get("SensitivityLabelId") or r.get("SensitivityLabel"),
            action=r.get("Action"),
        ))

    # AISystemPlugin / message context describe the host surface (Word, Teams…).
    contexts = copilot.get("Contexts") or []
    app_host = event.get("AppHost") or copilot.get("AppHost") or (contexts[0].get("Type") if contexts else None)

    # The Activity API does not carry prompt/response text (it lives in the
    # substrate, reachable via Purview eDiscovery) — Messages only expose
    # metadata such as the per-message jailbreak verdict.
    prompt = completion = None
    jailbreak = False
    for m in copilot.get("Messages", []) or []:
        jailbreak = jailbreak or bool(m.get("JailbreakDetected"))
        if m.get("isPrompt") or m.get("IsPrompt"):
            prompt = m.get("Text")
        else:
            completion = m.get("Text")

    # Model name is exposed under ModelTransparencyDetails, not the usual keys.
    model = None
    for mt in copilot.get("ModelTransparencyDetails") or []:
        if mt.get("ModelName"):
            model = mt["ModelName"]
            break

    # AISystemPlugin lists the built-in/connector plugins the interaction invoked
    # (e.g. BingWebSearch) — surface them as tool invocations.
    tools = [
        ToolInvocation(name=str(p.get("Name") or p.get("Id")), namespace=_as_text(p.get("Id")))
        for p in (copilot.get("AISystemPlugin") or []) if p.get("Name") or p.get("Id")
    ]

    # A Copilot Studio bot also surfaces here (the audit AppIdentity is
    # 'Copilot.Studio.…_<BotName>'). Canonicalize it to the same agent name/id the
    # App Insights (studio) feed uses, so the two feeds collapse onto one agent
    # instead of appearing as a generic "Copilot Studio" alongside the bot.
    app_identity = _as_text(event.get("AppIdentity") or event.get("ApplicationId"))
    studio_bot = copilot_studio_bot_name(app_identity)
    if studio_bot:
        agent_name = studio_bot
        agent_id = copilot_studio_agent_id(studio_bot)
    else:
        agent_name = str(event.get("CopilotApp") or app_host or "M365 Copilot")
        agent_id = app_identity

    failed = event.get("ResultStatus") in ("Failed", "Failure")
    return UnifiedAgentInteraction(
        interaction_id=str(event.get("Id") or uuid.uuid4()),
        trace_id=_as_text(copilot.get("ThreadId") or event.get("Id")),
        parent_id=_as_text(copilot.get("MessageId")),
        source=AgentType.m365,
        agent_name=agent_name,
        agent_id=agent_id,
        timestamp=_parse_dt(event.get("CreationTime")),
        user=_as_text(event.get("UserId") or event.get("UserKey")),
        application=_as_text(app_host),
        operation=str(event.get("Operation") or "CopilotInteraction"),
        prompt=_as_text(prompt),
        completion=_as_text(completion),
        model=_as_text(model),
        latency_ms=None,
        status="error" if (failed or jailbreak) else "ok",
        error="Jailbreak detected" if jailbreak else None,
        tools=tools,
        accessed_resources=resources,
        raw=event,
    )


# ── Small coercion helpers ────────────────────────────────────────────────────────

def _flatten_gen_ai_messages(value: Any) -> Optional[str]:
    """
    Render a gen_ai message array as readable text.

    Azure AI Foundry stores prompts/responses as the OTel gen_ai message format,
    e.g. ``[{"role": "user", "parts": [{"type": "text", "content": "hi"}]}]``
    (``parts`` may instead be a plain ``content`` string). We flatten that to
    ``"user: hi"`` lines so the UI shows conversation text, not a JSON blob.

    Plain strings (Copilot Studio's already-readable text) and anything that
    isn't this shape pass straight through via :func:`_as_text`.
    """
    if value is None:
        return None
    data = value
    if isinstance(value, str):
        stripped = value.lstrip()
        if not stripped.startswith(("[", "{")):
            return value  # plain text — leave as-is
        try:
            data = json.loads(value)
        except (json.JSONDecodeError, ValueError):
            return value
    if isinstance(data, dict):
        data = [data]
    if not isinstance(data, list):
        return _as_text(data)

    lines: list[str] = []
    for msg in data:
        if not isinstance(msg, dict):
            continue
        role = str(msg.get("role") or "").strip()
        parts = msg.get("parts", msg.get("content"))
        texts: list[str] = []
        if isinstance(parts, list):
            for p in parts:
                if isinstance(p, dict):
                    t = p.get("content") or p.get("text")
                    if t:
                        texts.append(str(t))
                elif isinstance(p, str):
                    texts.append(p)
        elif isinstance(parts, str):
            texts.append(parts)
        text = " ".join(texts).strip()
        if text:
            lines.append(f"{role}: {text}" if role else text)
    return "\n\n".join(lines) if lines else _as_text(value)


def _as_text(value: Any) -> Optional[str]:
    if value is None:
        return None
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, default=str)
    except (TypeError, ValueError):
        return str(value)


def _as_int(value: Any) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (ValueError, TypeError):
        return None


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    if isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.now(timezone.utc)

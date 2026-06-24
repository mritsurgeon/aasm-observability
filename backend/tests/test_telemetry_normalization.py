"""
Epic 2 — telemetry normalization tests.

Verifies the three disparate source schemas (OTLP traces, Azure Event Hub /
Copilot Studio records, O365 Management Activity CopilotInteraction events) all
map correctly onto the single UnifiedAgentInteraction model.
"""
import pytest

from app.services.telemetry_ingestion import (
    AgentType,
    normalize_otlp,
    normalize_purview,
    normalize_app_insights,
    normalize_app_insights_foundry,
    copilot_studio_bot_name,
    copilot_studio_agent_id,
    _flatten_gen_ai_messages,
    _otlp_attrs,
    _nano_to_dt,
)
from app.services.pollers import _rows_to_records


# ── OTLP helpers ──────────────────────────────────────────────────────────────

def test_otlp_attr_unwrapping():
    attrs = _otlp_attrs([
        {"key": "gen_ai.request.model", "value": {"stringValue": "gpt-4o"}},
        {"key": "gen_ai.usage.input_tokens", "value": {"intValue": "42"}},
    ])
    assert attrs["gen_ai.request.model"] == "gpt-4o"
    assert attrs["gen_ai.usage.input_tokens"] == 42


def test_nano_to_dt_handles_blank():
    assert _nano_to_dt(None) is None
    assert _nano_to_dt("0") is None
    assert _nano_to_dt("1700000000000000000") is not None


# ── OTLP normalization ──────────────────────────────────────────────────────--

def _otlp_payload():
    return {
        "resourceSpans": [{
            "resource": {"attributes": [
                {"key": "service.name", "value": {"stringValue": "research-agent"}},
            ]},
            "scopeSpans": [{
                "spans": [
                    {
                        "traceId": "abc123", "spanId": "root1", "name": "chat gpt-4o",
                        "startTimeUnixNano": "1700000000000000000",
                        "endTimeUnixNano":   "1700000001000000000",
                        "attributes": [
                            {"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}},
                            {"key": "gen_ai.request.model", "value": {"stringValue": "gpt-4o"}},
                            {"key": "gen_ai.prompt", "value": {"stringValue": "What is the capital of France?"}},
                            {"key": "gen_ai.completion", "value": {"stringValue": "Paris."}},
                            {"key": "gen_ai.usage.input_tokens", "value": {"intValue": "10"}},
                            {"key": "gen_ai.usage.output_tokens", "value": {"intValue": "3"}},
                        ],
                        "status": {"code": 1},
                    },
                    {
                        "traceId": "abc123", "spanId": "tool1", "parentSpanId": "root1",
                        "name": "search_web",
                        "startTimeUnixNano": "1700000000200000000",
                        "endTimeUnixNano":   "1700000000500000000",
                        "attributes": [
                            {"key": "gen_ai.tool.name", "value": {"stringValue": "search_web"}},
                            {"key": "server.address", "value": {"stringValue": "api.search.com"}},
                        ],
                        "status": {"code": 1},
                    },
                ]
            }]
        }]
    }


def test_otlp_maps_root_and_tools():
    out = normalize_otlp(_otlp_payload(), default_source=AgentType.foundry)
    assert len(out) == 1
    ix = out[0]
    assert ix.source == AgentType.foundry
    assert ix.agent_name == "research-agent"
    assert ix.model == "gpt-4o"
    assert ix.prompt == "What is the capital of France?"
    assert ix.completion == "Paris."
    assert ix.prompt_tokens == 10
    assert ix.completion_tokens == 3
    assert ix.total_tokens == 13
    assert ix.latency_ms == pytest.approx(1000.0)
    # tool span captured + classified
    assert len(ix.tools) == 1
    assert ix.tools[0].name == "search_web"
    assert ix.tools[0].server == "api.search.com"
    # full span tree retained for the waterfall
    assert len(ix.spans) == 2
    assert {s.kind for s in ix.spans} == {"llm", "tool"}


def test_otlp_groups_by_trace():
    payload = _otlp_payload()
    # add a second independent trace
    payload["resourceSpans"][0]["scopeSpans"][0]["spans"].append({
        "traceId": "xyz789", "spanId": "r2", "name": "chat",
        "startTimeUnixNano": "1700000002000000000",
        "endTimeUnixNano":   "1700000002500000000",
        "attributes": [{"key": "gen_ai.request.model", "value": {"stringValue": "claude"}}],
        "status": {"code": 1},
    })
    out = normalize_otlp(payload)
    assert len(out) == 2
    assert {ix.trace_id for ix in out} == {"abc123", "xyz789"}


def test_otlp_error_status():
    payload = _otlp_payload()
    payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["status"] = {
        "code": 2, "message": "rate limited"
    }
    ix = normalize_otlp(payload)[0]
    assert ix.status == "error"
    assert ix.error == "rate limited"


# ── Application Insights (KQL) normalization ──────────────────────────────────

def test_app_insights_rows_to_records():
    payload = {"tables": [{
        "name": "PrimaryResult",
        "columns": [{"name": "agent_name"}, {"name": "prompt_tokens"}],
        "rows": [["Research Agent", 42], ["HR Bot", 7]],
    }]}
    records = _rows_to_records(payload)
    assert records == [
        {"agent_name": "Research Agent", "prompt_tokens": 42},
        {"agent_name": "HR Bot", "prompt_tokens": 7},
    ]


def test_app_insights_empty_response():
    assert _rows_to_records({"tables": []}) == []
    assert _rows_to_records({}) == []


def test_app_insights_foundry_row():
    row = {
        "timestamp": "2026-06-22T10:00:00Z", "id": "dep-1", "operation_Id": "trace-1",
        "agent_name": "Research Agent", "operation": "chat",
        "model": "gpt-4o", "prompt": "Summarize Q2", "completion": "Revenue rose 12%.",
        "prompt_tokens": 120, "completion_tokens": 30, "duration_ms": 875.0, "success": True,
    }
    ix = normalize_app_insights(row, source=AgentType.foundry)
    assert ix.source == AgentType.foundry
    assert ix.interaction_id == "appinsights-foundry-dep-1"
    assert ix.trace_id == "trace-1"
    assert ix.agent_name == "Research Agent"
    assert ix.model == "gpt-4o"
    assert ix.prompt == "Summarize Q2"
    assert ix.total_tokens == 150          # derived when not projected
    assert ix.latency_ms == 875.0
    assert ix.status == "ok"


def test_app_insights_studio_row_defaults_and_error():
    # Minimal Studio row: missing agent name → source-specific default; success=False → error.
    row = {"itemId": "evt-9", "success": "False", "Question": "Help", "Answer": "Sure"}
    ix = normalize_app_insights(row, source=AgentType.studio)
    assert ix.source == AgentType.studio
    assert ix.interaction_id == "appinsights-studio-evt-9"
    assert ix.agent_name == "copilot-studio-bot"
    assert ix.prompt == "Help"
    assert ix.status == "error"


def test_app_insights_nested_customdimensions_fallback():
    row = {"id": "x1", "customDimensions": '{"gen_ai.request.model": "claude", "error": "boom"}'}
    ix = normalize_app_insights(row, source=AgentType.foundry)
    assert ix.model == "claude"
    assert ix.status == "error"
    assert ix.error == "boom"


def test_app_insights_foundry_genai_messages_flattened():
    # Shape the production Foundry KQL emits: gen_ai message arrays as JSON text.
    row = {
        "timestamp": "2026-06-23T15:40:34Z", "id": "trace-1", "operation_Id": "trace-1",
        "agent_name": "FinanceAgent", "agent_id": "FinanceAgent:2", "operation": "invoke_agent",
        "model": "grok-4.3", "prompt_tokens": 182, "completion_tokens": 143,
        "duration_ms": 1200.0, "success": True,
        "prompt": '[{"role": "system", "parts": [{"type": "text", "content": "You are an agent"}]},'
                  ' {"role": "user", "parts": [{"type": "text", "content": "help me"}]}]',
        "completion": '[{"role": "assistant", "parts": [{"type": "text", "content": "Sure!"}]}]',
    }
    ix = normalize_app_insights(row, source=AgentType.foundry)
    assert ix.agent_name == "FinanceAgent"
    assert ix.prompt == "system: You are an agent\n\nuser: help me"
    assert ix.completion == "assistant: Sure!"
    assert ix.total_tokens == 325
    assert ix.latency_ms == 1200.0


def test_app_insights_studio_paired_turn():
    # Shape the production Studio KQL emits: already-readable text passes through.
    row = {
        "timestamp": "2026-06-23T15:46:31Z", "id": "act-9", "operation_Id": "conv-1",
        "agent_name": "SalesAgent", "user": "pva-studio-abc", "application": "pva-studio",
        "operation": "DialogTurn", "prompt": "whats our latest sales figures",
        "completion": "I'm sorry, I couldn't retrieve internal figures.", "duration_ms": 28000.0,
    }
    ix = normalize_app_insights(row, source=AgentType.studio)
    assert ix.source == AgentType.studio
    assert ix.interaction_id == "appinsights-studio-act-9"
    assert ix.agent_name == "SalesAgent"
    assert ix.prompt == "whats our latest sales figures"
    assert ix.completion.startswith("I'm sorry")
    assert ix.application == "pva-studio"


def test_app_insights_foundry_groups_spans_into_waterfall():
    # Two spans of one trace (the real Foundry shape) → one interaction + span tree.
    rows = [
        {"timestamp": "2026-06-23T15:40:34Z", "operation_Id": "trace-1", "id": "span-agent",
         "operation_ParentId": "outside-root", "name": "invoke_agent FinanceAgent:2",
         "duration": 9968.8, "success": True, "op": "invoke_agent", "span_type": "agent",
         "agent_name": "FinanceAgent", "agent_id": "FinanceAgent:2", "model": "grok-4.3",
         "input_messages": '[{"role": "user", "parts": [{"type": "text", "content": "help"}]}]',
         "output_messages": '[{"role": "assistant", "parts": [{"type": "text", "content": "sure"}]}]'},
        {"timestamp": "2026-06-23T15:40:34.1Z", "operation_Id": "trace-1", "id": "span-chat",
         "operation_ParentId": "span-agent", "name": "chat grok-4.3",
         "duration": 9877.0, "success": True, "op": "chat", "span_type": "agent",
         "agent_name": "FinanceAgent", "model": "grok-4.3",
         "prompt_tokens": 182, "completion_tokens": 143},
    ]
    out = normalize_app_insights_foundry(rows)
    assert len(out) == 1
    ix = out[0]
    assert ix.interaction_id == "appinsights-foundry-trace-1"
    assert ix.agent_name == "FinanceAgent"
    assert ix.model == "grok-4.3"
    assert ix.latency_ms == 9968.8                # root (invoke_agent) duration
    assert ix.total_tokens == 325                 # pulled from the chat span
    assert ix.prompt == "user: help"
    assert ix.completion == "assistant: sure"
    # full span tree retained for the waterfall, correctly classified + linked
    assert len(ix.spans) == 2
    kinds = {s.span_id: s.kind for s in ix.spans}
    assert kinds == {"span-agent": "agent", "span-chat": "llm"}
    chat = next(s for s in ix.spans if s.span_id == "span-chat")
    assert chat.parent_span_id == "span-agent"


def test_app_insights_foundry_tool_span_becomes_invocation():
    rows = [
        {"timestamp": "2026-06-23T15:40:34Z", "operation_Id": "t2", "id": "root",
         "operation_ParentId": None, "name": "invoke_agent", "duration": 500, "success": True,
         "op": "invoke_agent", "span_type": "agent", "agent_name": "ResearchAgent"},
        {"timestamp": "2026-06-23T15:40:34.2Z", "operation_Id": "t2", "id": "tcall",
         "operation_ParentId": "root", "name": "execute_tool web_search", "duration": 120,
         "success": True, "op": "execute_tool", "tool": "web_search"},
    ]
    ix = normalize_app_insights_foundry(rows)[0]
    assert len(ix.spans) == 2
    assert any(s.kind == "tool" for s in ix.spans)
    assert len(ix.tools) == 1
    assert ix.tools[0].name == "web_search"


def test_flatten_gen_ai_messages_passthrough_and_parse():
    assert _flatten_gen_ai_messages(None) is None
    assert _flatten_gen_ai_messages("plain text") == "plain text"
    assert _flatten_gen_ai_messages('[{"role": "user", "content": "hi"}]') == "user: hi"
    # malformed JSON falls back to the raw string
    assert _flatten_gen_ai_messages("[not json") == "[not json"


# ── O365 Management Activity (M365 Copilot) normalization ──────────────────────

def test_purview_copilot_interaction_with_resources():
    event = {
        "Id": "evt-1", "CreationTime": "2026-06-22T09:30:00",
        "Operation": "CopilotInteraction", "UserId": "alice@contoso.com",
        "AppHost": "Word", "CopilotApp": "M365 Chat",
        "CopilotEventData": {
            "ThreadId": "thread-9",
            "Messages": [
                {"isPrompt": True, "Text": "Summarize the Q3 report"},
                {"isPrompt": False, "Text": "Revenue grew 12%."},
            ],
            "AccessedResources": [
                {"Name": "Q3.docx", "Type": "SharePoint",
                 "SiteUrl": "https://contoso.sharepoint.com/q3",
                 "SensitivityLabelId": "Confidential"},
                {"Name": "budget.xlsx", "Type": "OneDrive"},
            ],
        },
    }
    ix = normalize_purview(event)
    assert ix.source == AgentType.m365
    assert ix.user == "alice@contoso.com"
    assert ix.application == "Word"
    assert ix.operation == "CopilotInteraction"
    assert ix.prompt == "Summarize the Q3 report"
    assert ix.completion == "Revenue grew 12%."
    assert len(ix.accessed_resources) == 2
    r0 = ix.accessed_resources[0]
    assert r0.name == "Q3.docx"
    assert r0.type == "SharePoint"
    assert r0.sensitivity_label == "Confidential"


def test_purview_handles_missing_event_data():
    ix = normalize_purview({"Id": "e", "Operation": "CopilotInteraction"})
    assert ix.source == AgentType.m365
    assert ix.accessed_resources == []
    assert ix.agent_name  # never empty


def test_copilot_studio_bot_name_extraction():
    ai = "Copilot.Studio.Default-db36848a-130e-491f-bd34-51cd52ac8608-crf91_SalesAgent"
    assert copilot_studio_bot_name(ai) == "SalesAgent"
    assert copilot_studio_bot_name("M365Chat") is None      # not a Studio identity
    assert copilot_studio_bot_name(None) is None


def test_copilot_studio_identity_unifies_across_feeds():
    """A Copilot Studio bot from the O365 audit (m365) and from App Insights
    (studio) must collapse onto one agent identity (name + canonical agent_id),
    while each keeps its own source."""
    audit = normalize_purview({
        "Id": "evt-x", "Operation": "CopilotInteraction", "UserId": "ian@aperaturelabs.biz",
        "AppHost": "Copilot Studio",
        "AppIdentity": "Copilot.Studio.Default-db36848a-130e-491f-bd34-51cd52ac8608-crf91_SalesAgent",
        "CopilotEventData": {"ThreadId": "19:abc@thread.v2"},
    })
    studio = normalize_app_insights(
        {"id": "r1", "agent_name": "SalesAgent", "user": "pva-studio874ea89c", "operation": "DialogTurn"},
        source=AgentType.studio,
    )
    assert audit.source == AgentType.m365 and studio.source == AgentType.studio
    assert audit.agent_name == "SalesAgent" == studio.agent_name
    assert audit.agent_id == studio.agent_id == copilot_studio_agent_id("SalesAgent")
    assert audit.agent_id == "copilot-studio:salesagent"


def test_app_insights_foundry_keeps_native_agent_id():
    """The canonical-key rewrite is Studio-only; Foundry keeps its own agent_id."""
    ix = normalize_app_insights(
        {"id": "f1", "agent_name": "FinanceAgent", "agent_id": "FinanceAgent:2"},
        source=AgentType.foundry,
    )
    assert ix.agent_id == "FinanceAgent:2"


def test_purview_enriches_model_plugins_and_jailbreak():
    """Fields the Activity API does carry but a naive map drops: model name
    (ModelTransparencyDetails), plugins (AISystemPlugin), and jailbreak verdict."""
    event = {
        "Id": "evt-2", "Operation": "CopilotInteraction", "UserId": "ian@contoso.com",
        "CopilotEventData": {
            "AppHost": "Office",
            "Messages": [
                {"Id": "1", "isPrompt": True, "JailbreakDetected": True},
                {"Id": "2", "isPrompt": False, "JailbreakDetected": False},
            ],
            "AISystemPlugin": [{"Id": "BingWebSearch", "Name": "BuiltIn"}],
            "ModelTransparencyDetails": [{"ModelName": "gpt-53-medium", "ModelProviderName": "OpenAI"}],
        },
    }
    ix = normalize_purview(event)
    assert ix.application == "Office"          # read from CopilotEventData.AppHost
    assert ix.model == "gpt-53-medium"
    assert [t.name for t in ix.tools] == ["BuiltIn"]
    assert ix.status == "error"                # jailbreak flagged, not a silent ok
    assert ix.error == "Jailbreak detected"


# ── Payload masking (Security_Admin gate) ─────────────────────────────────────

def test_mask_redacts_prompt_completion_and_tool_payloads():
    from app.telemetry import _mask, REDACTED
    payload = {
        "prompt": "secret question", "completion": "secret answer",
        "tools": [{"name": "search", "arguments": "q=ssn", "result": "123-45-6789"}],
    }
    masked = _mask(payload, reveal=False)
    assert masked["prompt"] == REDACTED
    assert masked["completion"] == REDACTED
    assert masked["tools"][0]["arguments"] == REDACTED
    assert masked["tools"][0]["result"] == REDACTED
    assert masked["tools"][0]["name"] == "search"   # non-sensitive field preserved


def test_mask_reveal_passthrough():
    from app.telemetry import _mask
    payload = {"prompt": "hi", "completion": "yo", "tools": []}
    assert _mask(payload, reveal=True) == payload


# ── Copilot Studio cross-feed de-duplication ──────────────────────────────────

def test_merge_copilot_studio_dupes_pairs_nearest_and_preserves_distinct():
    from app.telemetry import _merge_copilot_studio_dupes
    guid = "874ea89c-f2fa-4e93-a778-f74b2a3280b7"
    payloads = [
        {"interaction_id": "s1", "source": "studio", "agent_id": "copilot-studio:salesagent",
         "user": f"pva-studio{guid}", "timestamp": "2026-06-23T15:46:31+00:00",
         "prompt": "hi", "completion": "hello", "latency_ms": 28482, "accessed_resources": [], "tools": [],
         "raw": {"operation_Id": "183d"}},
        # same turn via audit → merges into s1 (grounding + DLP)
        {"interaction_id": "m1", "source": "m365", "agent_id": "copilot-studio:salesagent",
         "user": "ian@aperaturelabs.biz", "timestamp": "2026-06-23T15:46:31+00:00",
         "prompt": None, "completion": None, "accessed_resources": [{"name": "Q3.docx"}], "tools": [],
         "status": "ok", "raw": {"UserKey": guid}},
        # a DIFFERENT turn 11s earlier must NOT be consumed by the merge
        {"interaction_id": "m2", "source": "m365", "agent_id": "copilot-studio:salesagent",
         "user": "ian@aperaturelabs.biz", "timestamp": "2026-06-23T15:46:20+00:00",
         "accessed_resources": [], "tools": [], "status": "ok", "raw": {"UserKey": guid}},
        {"interaction_id": "f1", "source": "foundry", "agent_id": "FinanceAgent:2",
         "timestamp": "2026-06-23T15:00:00+00:00"},
    ]
    out = {p["interaction_id"]: p for p in _merge_copilot_studio_dupes(payloads)}
    assert set(out) == {"s1", "m2", "f1"}                 # m1 folded into s1
    assert out["s1"]["merged_sources"] == ["studio", "m365"]
    assert out["s1"]["prompt"] == "hi"                    # studio content kept
    assert len(out["s1"]["accessed_resources"]) == 1      # audit grounding merged in
    assert "merged_sources" not in out["m2"]              # distinct turn untouched


def test_merge_skips_when_outside_time_tolerance():
    from app.telemetry import _merge_copilot_studio_dupes
    guid = "874ea89c-f2fa-4e93-a778-f74b2a3280b7"
    payloads = [
        {"interaction_id": "s1", "source": "studio", "agent_id": "copilot-studio:salesagent",
         "user": f"pva-studio{guid}", "timestamp": "2026-06-23T15:46:31+00:00", "tools": []},
        {"interaction_id": "m1", "source": "m365", "agent_id": "copilot-studio:salesagent",
         "user": "ian@x", "timestamp": "2026-06-23T15:40:00+00:00", "tools": [], "raw": {"UserKey": guid}},
    ]
    out = _merge_copilot_studio_dupes(payloads)
    assert len(out) == 2                                  # ~6min apart > tolerance → no merge


# ── SDK → unified telemetry bridge ────────────────────────────────────────────

@pytest.mark.asyncio
async def test_bridge_aggregates_session_events():
    """Two SDK events in one session fold into a single source='custom' interaction."""
    import json
    from types import SimpleNamespace
    from datetime import datetime, timezone
    from unittest.mock import AsyncMock, patch
    import app.telemetry as tel

    store: dict[str, dict] = {}

    class FakePg:
        async def fetchrow(self, _q, iid):
            return {"payload": store[iid]} if iid in store else None

    async def fake_store(ix, broadcast=True):
        store[ix.interaction_id] = json.loads(ix.model_dump_json())

    def ev(etype, name, md, ts):
        return SimpleNamespace(agent_id="researcher", session_id="sess-1", type=etype,
                               name=name, metadata=md, parent_id=None, timestamp=ts)

    t0 = datetime(2026, 6, 22, 10, 0, 0, tzinfo=timezone.utc)
    t1 = datetime(2026, 6, 22, 10, 0, 1, tzinfo=timezone.utc)

    with patch.object(tel, "get_pg", AsyncMock(return_value=FakePg())), \
         patch.object(tel, "store_interaction", fake_store):
        await tel.bridge_event(ev("llm_call", "chat", {"model": "gpt-4o", "prompt": "hi", "completion": "yo",
                                                        "usage": {"prompt_tokens": 5, "completion_tokens": 2},
                                                        "duration_ms": 800}, t0), "e1")
        await tel.bridge_event(ev("tool_call", "search_web", {"input": "q", "output": "r", "duration_ms": 200}, t1), "e2")

    ix = store["sdk-sess-1"]
    assert ix["source"] == "custom"
    assert ix["agent_name"] == "researcher"
    assert ix["model"] == "gpt-4o"
    assert ix["prompt"] == "hi" and ix["completion"] == "yo"
    assert ix["prompt_tokens"] == 5 and ix["total_tokens"] == 7
    assert len(ix["spans"]) == 2                      # both events recorded for the waterfall
    assert len(ix["tools"]) == 1                      # only the tool_call became a ToolInvocation
    assert ix["tools"][0]["name"] == "search_web"
    assert ix["latency_ms"] == 1000.0                 # 800 + 200

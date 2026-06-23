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
    normalize_eventhub,
    normalize_purview,
    _otlp_attrs,
    _nano_to_dt,
)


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


# ── Event Hub (Copilot Studio) normalization ──────────────────────────────────

def test_eventhub_flat_customdimensions():
    record = {
        "id": "conv-1", "time": "2026-06-22T10:00:00Z", "success": "True",
        "duration": 250,
        "customDimensions": {
            "BotName": "HR Assistant", "BotId": "bot-42", "ChannelId": "msteams",
            "UserId": "user@contoso.com",
            "Prompt": "How many vacation days do I have?",
            "Response": "You have 12 days.",
            "Model": "gpt-4o-mini",
            "PromptTokens": "30", "CompletionTokens": "8",
        },
    }
    ix = normalize_eventhub(record)
    assert ix.source == AgentType.studio
    assert ix.agent_name == "HR Assistant"
    assert ix.agent_id == "bot-42"
    assert ix.user == "user@contoso.com"
    assert ix.prompt.startswith("How many")
    assert ix.completion == "You have 12 days."
    assert ix.model == "gpt-4o-mini"
    assert ix.prompt_tokens == 30
    assert ix.latency_ms == 250.0
    assert ix.status == "ok"


def test_eventhub_customdimensions_as_json_string():
    record = {"id": "c2", "customDimensions": '{"BotName": "Bot", "success": "False"}'}
    ix = normalize_eventhub(record)
    assert ix.agent_name == "Bot"
    assert ix.status == "error"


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

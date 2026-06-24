"""
M365 Copilot Graph integration tests.

Step 1: the Entra ID token layer (GraphTokenProvider) — token extraction and
caching/expiry behaviour, with no real network or wall-clock dependency.
Step 2: the per-user getAllEnterpriseInteractions polling function — URL, date
range filter, and $top construction.
"""
from datetime import datetime, timedelta, timezone

import pytest

from types import SimpleNamespace

from app.services.graph_copilot import (
    GraphTokenProvider,
    GRAPH_SCOPE,
    build_date_filter,
    interactions_url,
    window_around,
    fetch_user_interactions,
    fetch_all_user_interactions,
    app_class_to_name,
    parse_interaction,
    pair_interactions,
    enrich_interaction,
    select_pair,
)


class _FakeResponse:
    def __init__(self, payload: dict):
        self._payload = payload

    def raise_for_status(self):
        return None

    def json(self):
        return self._payload


class _FakeHttp:
    """Records every POST and returns a canned token response."""

    def __init__(self, payload: dict):
        self._payload = payload
        self.calls: list[tuple[str, dict]] = []

    async def post(self, url: str, *, data: dict):
        self.calls.append((url, data))
        return _FakeResponse(self._payload)


class _FakeGraphHttp:
    """Serves a token on POST and a canned interactions page on GET, recording both."""

    def __init__(self, token_payload: dict, get_payload: dict):
        self._token_payload = token_payload
        self._get_payload = get_payload
        self.get_calls: list[dict] = []

    async def post(self, url: str, *, data: dict):
        return _FakeResponse(self._token_payload)

    async def get(self, url: str, *, params: dict, headers: dict):
        self.get_calls.append({"url": url, "params": params, "headers": headers})
        return _FakeResponse(self._get_payload)


class _PagingGraphHttp:
    """Serves a sequence of GET pages; tolerates the params-less nextLink calls."""

    def __init__(self, token_payload: dict, pages: list[dict]):
        self._token_payload = token_payload
        self._pages = pages
        self.get_calls: list[dict] = []

    async def post(self, url: str, *, data: dict):
        return _FakeResponse(self._token_payload)

    async def get(self, url: str, *, params: dict = None, headers: dict = None):
        idx = len(self.get_calls)
        self.get_calls.append({"url": url, "params": params, "headers": headers})
        return _FakeResponse(self._pages[idx])


def _provider(now):
    return GraphTokenProvider(
        tenant_id="tenant-123",
        client_id="client-abc",
        client_secret="s3cret",
        now=now,
    )


@pytest.mark.asyncio
async def test_extracts_token_and_sends_client_credentials():
    http = _FakeHttp({"access_token": "tok-AAA", "expires_in": 3600})
    provider = _provider(now=lambda: 0.0)

    token = await provider.get_token(http)

    assert token == "tok-AAA"
    url, data = http.calls[0]
    assert url == "https://login.microsoftonline.com/tenant-123/oauth2/v2.0/token"
    assert data["grant_type"] == "client_credentials"
    assert data["scope"] == GRAPH_SCOPE
    assert data["client_id"] == "client-abc"
    assert data["client_secret"] == "s3cret"


@pytest.mark.asyncio
async def test_caches_token_until_near_expiry():
    http = _FakeHttp({"access_token": "tok-AAA", "expires_in": 3600})
    clock = {"t": 0.0}
    provider = _provider(now=lambda: clock["t"])

    first = await provider.get_token(http)
    clock["t"] = 1000.0  # well within the 3600s lifetime
    second = await provider.get_token(http)

    assert first == second == "tok-AAA"
    assert len(http.calls) == 1  # cached — no second network call


@pytest.mark.asyncio
async def test_refetches_after_expiry():
    http = _FakeHttp({"access_token": "tok-AAA", "expires_in": 3600})
    clock = {"t": 0.0}
    provider = _provider(now=lambda: clock["t"])

    await provider.get_token(http)
    # Past the lifetime minus the 60s skew → must re-auth.
    clock["t"] = 3600.0
    http._payload = {"access_token": "tok-BBB", "expires_in": 3600}
    refreshed = await provider.get_token(http)

    assert refreshed == "tok-BBB"
    assert len(http.calls) == 2


@pytest.mark.asyncio
async def test_invalidate_forces_refetch():
    http = _FakeHttp({"access_token": "tok-AAA", "expires_in": 3600})
    provider = _provider(now=lambda: 0.0)

    await provider.get_token(http)
    provider.invalidate()
    await provider.get_token(http)

    assert len(http.calls) == 2


def test_requires_all_credentials():
    with pytest.raises(ValueError):
        GraphTokenProvider(tenant_id="", client_id="c", client_secret="s")


# ── Step 2: per-user polling ──────────────────────────────────────────────────

def test_build_date_filter_emits_both_bounds():
    start = datetime(2025, 11, 24, 0, 0, 0, tzinfo=timezone.utc)
    end = datetime(2025, 11, 25, 0, 0, 0, tzinfo=timezone.utc)
    assert build_date_filter(start, end) == (
        "createdDateTime gt 2025-11-24T00:00:00Z and "
        "createdDateTime lt 2025-11-25T00:00:00Z"
    )


def test_build_date_filter_normalizes_non_utc_tz():
    # A +02:00 instant must be converted to its UTC literal.
    start = datetime(2025, 11, 24, 2, 0, 0, tzinfo=timezone(timedelta(hours=2)))
    end = datetime(2025, 11, 24, 12, 0, 0, tzinfo=timezone.utc)
    assert build_date_filter(start, end).startswith("createdDateTime gt 2025-11-24T00:00:00Z")


def test_build_date_filter_rejects_inverted_range():
    t = datetime(2025, 11, 24, tzinfo=timezone.utc)
    with pytest.raises(ValueError):
        build_date_filter(t, t)


def test_interactions_url_is_per_user():
    assert interactions_url("user-9") == (
        "https://graph.microsoft.com/v1.0/copilot/users/user-9"
        "/interactionHistory/getAllEnterpriseInteractions"
    )


def test_window_around_brackets_creation_time():
    ct = datetime(2025, 11, 24, 12, 0, 0, tzinfo=timezone.utc)
    start, end = window_around(ct, before=timedelta(minutes=5), after=timedelta(minutes=5))
    assert start == datetime(2025, 11, 24, 11, 55, 0, tzinfo=timezone.utc)
    assert end == datetime(2025, 11, 24, 12, 5, 0, tzinfo=timezone.utc)


@pytest.mark.asyncio
async def test_fetch_user_interactions_builds_request_and_returns_page():
    page = {"value": [{"id": "1", "interactionType": "userPrompt"}]}
    http = _FakeGraphHttp(
        token_payload={"access_token": "tok-AAA", "expires_in": 3600},
        get_payload=page,
    )
    provider = GraphTokenProvider("t", "c", "s", now=lambda: 0.0)
    start = datetime(2025, 11, 24, 0, 0, 0, tzinfo=timezone.utc)
    end = datetime(2025, 11, 25, 0, 0, 0, tzinfo=timezone.utc)

    result = await fetch_user_interactions(http, provider, "user-9", start, end)

    assert result == page
    call = http.get_calls[0]
    assert call["url"].endswith("/copilot/users/user-9/interactionHistory/getAllEnterpriseInteractions")
    assert call["params"]["$filter"] == (
        "createdDateTime gt 2025-11-24T00:00:00Z and "
        "createdDateTime lt 2025-11-25T00:00:00Z"
    )
    assert call["params"]["$top"] == 100
    assert call["headers"]["Authorization"] == "Bearer tok-AAA"


# ── Step 3: pagination loop ────────────────────────────────────────────────────

def _range():
    return (
        datetime(2025, 11, 24, 0, 0, 0, tzinfo=timezone.utc),
        datetime(2025, 11, 25, 0, 0, 0, tzinfo=timezone.utc),
    )


@pytest.mark.asyncio
async def test_pagination_aggregates_all_pages():
    pages = [
        {"value": [{"id": "1"}, {"id": "2"}], "@odata.nextLink": "https://graph.microsoft.com/next-page-2"},
        {"value": [{"id": "3"}]},  # no nextLink → last page
    ]
    http = _PagingGraphHttp({"access_token": "tok-AAA", "expires_in": 3600}, pages)
    provider = GraphTokenProvider("t", "c", "s", now=lambda: 0.0)
    start, end = _range()

    items = await fetch_all_user_interactions(http, provider, "user-9", start, end)

    assert [i["id"] for i in items] == ["1", "2", "3"]
    assert len(http.get_calls) == 2
    # First call hits the per-user endpoint with the filter; second follows nextLink verbatim.
    assert http.get_calls[0]["url"].endswith("/getAllEnterpriseInteractions")
    assert http.get_calls[0]["params"]["$filter"].startswith("createdDateTime gt")
    assert http.get_calls[1]["url"] == "https://graph.microsoft.com/next-page-2"
    assert http.get_calls[1]["params"] is None  # nextLink already encodes state
    assert http.get_calls[1]["headers"]["Authorization"] == "Bearer tok-AAA"


@pytest.mark.asyncio
async def test_pagination_single_page():
    http = _PagingGraphHttp(
        {"access_token": "tok-AAA", "expires_in": 3600},
        [{"value": [{"id": "1"}]}],
    )
    provider = GraphTokenProvider("t", "c", "s", now=lambda: 0.0)
    start, end = _range()

    items = await fetch_all_user_interactions(http, provider, "user-9", start, end)

    assert [i["id"] for i in items] == ["1"]
    assert len(http.get_calls) == 1


@pytest.mark.asyncio
async def test_pagination_raises_past_max_pages():
    # Every page carries a nextLink → would loop forever without the cap.
    pages = [{"value": [{"id": str(i)}], "@odata.nextLink": "https://graph.microsoft.com/p"} for i in range(5)]
    http = _PagingGraphHttp({"access_token": "tok-AAA", "expires_in": 3600}, pages)
    provider = GraphTokenProvider("t", "c", "s", now=lambda: 0.0)
    start, end = _range()

    with pytest.raises(RuntimeError):
        await fetch_all_user_interactions(http, provider, "user-9", start, end, max_pages=3)


# ── Step 4: normalization & enrichment ────────────────────────────────────────

def test_app_class_to_name_known_and_fallback():
    assert app_class_to_name("IPM.SkypeTeams.Message.Copilot.Teams") == "Copilot in Teams"
    assert app_class_to_name("IPM.SkypeTeams.Message.Copilot.BizChat") == "Microsoft 365 Copilot Chat"
    assert app_class_to_name("IPM.SkypeTeams.Message.Copilot.Photoshop") == "Photoshop"  # fallback
    assert app_class_to_name(None) is None


def test_parse_interaction_extracts_user_prompt():
    # Realistic userPrompt record (from Microsoft Learn docs example 2).
    rec = {
        "id": "1732148356886",
        "sessionId": "19:abc@thread.v2",
        "requestId": "f128b7a9-657e-b420-201e-5602114a29f4",
        "appClass": "IPM.SkypeTeams.Message.Copilot.BizChat",
        "interactionType": "userPrompt",
        "createdDateTime": "2024-11-21T00:19:16.886Z",
        "from": {"user": {"id": "4db02e4b-d144-400e-b194-53253a34c5be"}},
        "body": {"contentType": "text", "content": "What should be on my radar from emails last week?"},
    }
    p = parse_interaction(rec)
    assert p["id"] == "1732148356886"
    assert p["app_name"] == "Microsoft 365 Copilot Chat"
    assert p["interaction_type"] == "userPrompt"
    assert p["text"] == "What should be on my radar from emails last week?"
    assert p["user_id"] == "4db02e4b-d144-400e-b194-53253a34c5be"
    assert p["session_id"] == "19:abc@thread.v2"


def test_parse_interaction_safe_on_sparse_record():
    # Missing body/from must not raise and must yield Nones.
    p = parse_interaction({"id": "x", "interactionType": "aiResponse"})
    assert p["id"] == "x"
    assert p["text"] is None
    assert p["user_id"] is None
    assert p["app_name"] is None


def test_parse_interaction_safe_on_empty_dict():
    p = parse_interaction({})
    assert p["id"] is None
    assert p["text"] is None


def test_pair_interactions_joins_prompt_and_response():
    records = [
        {
            "id": "2", "sessionId": "s1", "requestId": "r1",
            "appClass": "IPM.SkypeTeams.Message.Copilot.Teams",
            "interactionType": "aiResponse", "createdDateTime": "2024-11-21T00:19:17Z",
            "body": {"content": "Here is your summary."},
        },
        {
            "id": "1", "sessionId": "s1", "requestId": "r1",
            "interactionType": "userPrompt", "createdDateTime": "2024-11-21T00:19:16Z",
            "from": {"user": {"id": "u-1"}},
            "body": {"content": "Summarize my meetings."},
        },
        {
            "id": "3", "sessionId": "s2", "requestId": "r2",
            "interactionType": "userPrompt",
            "body": {"content": "Another question"},
        },
    ]
    pairs = pair_interactions(records)
    assert len(pairs) == 2  # two distinct (session, request) groups
    first = pairs[0]  # first-seen key is (s1, r1)
    assert first["prompt"] == "Summarize my meetings."
    assert first["completion"] == "Here is your summary."
    assert first["app_name"] == "Copilot in Teams"  # backfilled from the aiResponse record
    assert first["user_id"] == "u-1"
    second = pairs[1]
    assert second["prompt"] == "Another question"
    assert second["completion"] is None  # no aiResponse seen


def test_enrich_interaction_fills_missing_text():
    unified = SimpleNamespace(prompt=None, completion=None, application=None, raw={"Id": "audit-1"})
    pair = {"prompt": "P", "completion": "C", "app_name": "Copilot in Word"}
    enrich_interaction(unified, pair)
    assert unified.prompt == "P"
    assert unified.completion == "C"
    assert unified.application == "Copilot in Word"
    assert unified.raw["graph_interaction"] == pair
    assert unified.raw["Id"] == "audit-1"  # original raw preserved


def test_enrich_interaction_preserves_existing_unless_overwrite():
    unified = SimpleNamespace(prompt="orig", completion=None, application="x", raw={})
    pair = {"prompt": "new", "completion": "C", "app_name": "Copilot in Word"}
    enrich_interaction(unified, pair)
    assert unified.prompt == "orig"      # not overwritten
    assert unified.completion == "C"     # was empty → filled
    assert unified.application == "x"    # not overwritten

    enrich_interaction(unified, pair, overwrite=True)
    assert unified.prompt == "new"       # forced


def test_select_pair_prefers_thread_id_match():
    pairs = [
        {"session_id": "s1", "prompt": "a", "created": "2024-11-21T00:00:00Z"},
        {"session_id": "s2", "prompt": "b", "created": "2024-11-21T00:00:00Z"},
    ]
    chosen = select_pair(pairs, thread_id="s2")
    assert chosen["prompt"] == "b"


def test_select_pair_single_pair_returned():
    pairs = [{"session_id": "sx", "prompt": "only"}]
    assert select_pair(pairs, thread_id="no-match")["prompt"] == "only"


def test_select_pair_closest_by_time_when_no_thread_match():
    ct = datetime(2024, 11, 21, 0, 0, 30, tzinfo=timezone.utc)
    pairs = [
        {"session_id": "s1", "prompt": "far", "created": "2024-11-21T00:05:00Z"},
        {"session_id": "s2", "prompt": "near", "created": "2024-11-21T00:00:20Z"},
    ]
    assert select_pair(pairs, creation_time=ct)["prompt"] == "near"


def test_select_pair_empty_is_none():
    assert select_pair([]) is None


# ── Step 4b: grounding links → resources ──────────────────────────────────────

def test_pair_interactions_accumulates_links():
    records = [
        {
            "id": "1", "sessionId": "s1", "requestId": "r1",
            "interactionType": "aiResponse", "conversationType": "bizchat",
            "body": {"content": "Here you go"},
            "links": [{"linkUrl": "https://x/file.pdf", "displayName": "file.pdf", "linkType": "File"}],
        },
    ]
    pairs = pair_interactions(records)
    assert pairs[0]["conversation_type"] == "bizchat"
    assert len(pairs[0]["links"]) == 1


def test_enrich_interaction_merges_grounding_links():
    from types import SimpleNamespace
    unified = SimpleNamespace(prompt=None, completion=None, application=None,
                              accessed_resources=[], raw={})
    pair = {
        "prompt": "P", "completion": "C", "app_name": "Copilot in Teams",
        "links": [
            {"linkUrl": "https://x/a.pdf", "displayName": "a.pdf", "linkType": "File"},
            {"linkUrl": "https://x/meeting", "displayName": "Standup", "linkType": "Meeting"},
        ],
    }
    enrich_interaction(unified, pair)
    urls = {r.url for r in unified.accessed_resources}
    assert urls == {"https://x/a.pdf", "https://x/meeting"}
    types = {r.type for r in unified.accessed_resources}
    assert types == {"File", "Meeting"}


def test_enrich_interaction_maps_attachments():
    from types import SimpleNamespace
    unified = SimpleNamespace(prompt=None, completion=None, application=None,
                              accessed_resources=[], raw={})
    pair = {
        "attachments": [
            {"attachmentId": "a1", "name": "report.docx", "contentUrl": "https://x/report.docx", "contentType": "reference"},
            {"attachmentId": "a2", "name": None, "contentUrl": None, "content": "{adaptive card}"},  # card, no url → skipped
        ],
    }
    enrich_interaction(unified, pair)
    assert len(unified.accessed_resources) == 1
    assert unified.accessed_resources[0].name == "report.docx"
    assert unified.accessed_resources[0].action == "attached"


def test_enrich_interaction_skips_duplicate_resource_urls():
    from types import SimpleNamespace
    from app.services.telemetry_ingestion import AccessedResource
    unified = SimpleNamespace(
        prompt=None, completion=None, application=None,
        accessed_resources=[AccessedResource(name="existing", url="https://x/a.pdf")],
        raw={},
    )
    pair = {"links": [{"linkUrl": "https://x/a.pdf", "displayName": "a.pdf", "linkType": "File"}]}
    enrich_interaction(unified, pair)
    assert len(unified.accessed_resources) == 1  # de-duplicated by URL

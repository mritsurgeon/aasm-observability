"""
Microsoft Graph — M365 Copilot interaction history client.

Polls the Graph `aiInteractionHistory: getAllEnterpriseInteractions` API, which
returns the actual user prompts and Copilot responses (unlike the O365
Management Activity audit feed in `pollers.py`, which only carries metadata).

Key facts verified against Microsoft Learn (2026-06):
  * Endpoint is PER USER — there is no tenant-wide variant:
        GET /v1.0/copilot/users/{id}/interactionHistory/getAllEnterpriseInteractions
    so a tenant sweep enumerates licensed users and polls each.
  * Application permission required: AiEnterpriseInteraction.Read.All
    (delegated is not supported). Token scope: https://graph.microsoft.com/.default
  * The $filter on createdDateTime is optional, but when used it MUST carry both
    a lower (gt) and upper (lt) bound.
  * Each aiInteraction is a single message — interactionType is "userPrompt" or
    "aiResponse"; the text lives in body.content. Prompt/response pairs share a
    sessionId/requestId.

Built as a small dependency-injected class so it is trivially unit-testable
without real network or wall-clock time.

This file currently implements Step 1 (the Entra ID token layer); later steps
add the polling, pagination, and normalization on top of it.
"""

from __future__ import annotations

import time
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Optional, Protocol

GRAPH_SCOPE = "https://graph.microsoft.com/.default"
GRAPH_BASE = "https://graph.microsoft.com/v1.0"
# Microsoft's recommended page size for this endpoint.
DEFAULT_TOP = 100
# Refresh slightly early so a token never expires mid-request.
_EXPIRY_SKEW_SECONDS = 60


class _HttpResponse(Protocol):
    def raise_for_status(self) -> Any: ...
    def json(self) -> Any: ...


class _HttpClient(Protocol):
    async def post(self, url: str, *, data: dict[str, Any]) -> _HttpResponse: ...
    async def get(self, url: str, **kwargs: Any) -> _HttpResponse: ...


class GraphTokenProvider:
    """
    Acquires and caches an Entra ID app-only access token via the OAuth 2.0
    client-credentials flow, for calling Microsoft Graph.

    The cached token is reused until it is within `_EXPIRY_SKEW_SECONDS` of
    expiry, at which point the next `get_token()` transparently fetches a fresh
    one. `now` is injectable so caching/expiry can be tested deterministically.
    """

    def __init__(
        self,
        tenant_id: str,
        client_id: str,
        client_secret: str,
        *,
        scope: str = GRAPH_SCOPE,
        now: Callable[[], float] = time.monotonic,
    ) -> None:
        if not (tenant_id and client_id and client_secret):
            raise ValueError("tenant_id, client_id and client_secret are required")
        self.tenant_id = tenant_id
        self.client_id = client_id
        self.client_secret = client_secret
        self.scope = scope
        self._now = now
        self._token: Optional[str] = None
        self._expires_at: float = 0.0

    @property
    def token_url(self) -> str:
        return f"https://login.microsoftonline.com/{self.tenant_id}/oauth2/v2.0/token"

    def _is_valid(self) -> bool:
        return self._token is not None and self._now() < (self._expires_at - _EXPIRY_SKEW_SECONDS)

    async def get_token(self, http: _HttpClient) -> str:
        """Return a valid bearer token, fetching a new one only when needed."""
        if self._is_valid():
            return self._token  # type: ignore[return-value]

        resp = await http.post(
            self.token_url,
            data={
                "grant_type": "client_credentials",
                "client_id": self.client_id,
                "client_secret": self.client_secret,
                "scope": self.scope,
            },
        )
        resp.raise_for_status()
        payload = resp.json()
        self._token = payload["access_token"]
        # Graph returns expires_in as seconds-from-now; default to the documented 3600.
        expires_in = float(payload.get("expires_in", 3600))
        self._expires_at = self._now() + expires_in
        return self._token

    def invalidate(self) -> None:
        """Drop the cached token (e.g. after a 401) so the next call re-auths."""
        self._token = None
        self._expires_at = 0.0


# ── Step 2: per-user interaction polling ──────────────────────────────────────────

def _graph_iso(dt: datetime) -> str:
    """Format a datetime as the UTC literal Graph expects: 2025-11-24T00:00:00Z."""
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def build_date_filter(start: datetime, end: datetime) -> str:
    """
    Build the createdDateTime OData filter. Graph rejects a half-open filter on
    this endpoint — when filtering by date you MUST supply both a lower (gt) and
    an upper (lt) bound, so we always emit the full range.
    """
    if end <= start:
        raise ValueError("end must be after start")
    return f"createdDateTime gt {_graph_iso(start)} and createdDateTime lt {_graph_iso(end)}"


def interactions_url(user_id: str) -> str:
    """The per-user getAllEnterpriseInteractions endpoint (no tenant-wide variant)."""
    return f"{GRAPH_BASE}/copilot/users/{user_id}/interactionHistory/getAllEnterpriseInteractions"


def window_around(
    creation_time: datetime,
    *,
    before: timedelta = timedelta(minutes=5),
    after: timedelta = timedelta(minutes=5),
) -> tuple[datetime, datetime]:
    """
    Derive a (start, end) range bracketing an O365 audit event's CreationTime.
    The buffer absorbs clock skew between the audit and interaction services so
    the matching prompt/response pair falls inside the window.
    """
    return creation_time - before, creation_time + after


async def fetch_user_interactions(
    http: _HttpClient,
    token_provider: GraphTokenProvider,
    user_id: str,
    start: datetime,
    end: datetime,
    *,
    top: int = DEFAULT_TOP,
) -> dict[str, Any]:
    """
    Fetch a single page of a user's Copilot interactions within [start, end].

    Returns the raw Graph JSON ({"value": [...], optionally "@odata.nextLink"});
    the nextLink pagination loop is layered on in Step 3.
    """
    token = await token_provider.get_token(http)
    resp = await http.get(
        interactions_url(user_id),
        params={"$filter": build_date_filter(start, end), "$top": top},
        headers={"Authorization": f"Bearer {token}"},
    )
    resp.raise_for_status()
    return resp.json()


# ── Step 3: pagination loop ────────────────────────────────────────────────────--

NEXT_LINK = "@odata.nextLink"
# Safety cap so a malformed/cyclic nextLink can never loop forever.
MAX_PAGES = 1000


async def fetch_all_user_interactions(
    http: _HttpClient,
    token_provider: GraphTokenProvider,
    user_id: str,
    start: datetime,
    end: datetime,
    *,
    top: int = DEFAULT_TOP,
    max_pages: int = MAX_PAGES,
) -> list[dict[str, Any]]:
    """
    Fetch every interaction for a user in [start, end], following Graph's
    `@odata.nextLink` until it is absent.

    The nextLink is an absolute URL that already encodes the $filter/$top/skip
    state, so follow-up pages are fetched verbatim (no params re-applied). The
    same bearer token is reused across pages. Returns the flattened `value`
    items from all pages.
    """
    items: list[dict[str, Any]] = []
    page = await fetch_user_interactions(http, token_provider, user_id, start, end, top=top)
    pages = 1
    while True:
        items.extend(page.get("value", []) or [])
        next_link = page.get(NEXT_LINK)
        if not next_link or pages >= max_pages:
            if next_link and pages >= max_pages:
                # Don't silently drop data — make truncation visible.
                raise RuntimeError(f"getAllEnterpriseInteractions exceeded {max_pages} pages for user {user_id}")
            break
        token = await token_provider.get_token(http)
        resp = await http.get(next_link, headers={"Authorization": f"Bearer {token}"})
        resp.raise_for_status()
        page = resp.json()
        pages += 1
    return items


# ── Step 4: normalization & enrichment ────────────────────────────────────────--

# appClass is a dotted IPM message class; its last segment names the host surface.
_APP_CLASS_NAMES = {
    "BizChat": "Microsoft 365 Copilot Chat",
    "Teams": "Copilot in Teams",
    "Word": "Copilot in Word",
    "Excel": "Copilot in Excel",
    "PowerPoint": "Copilot in PowerPoint",
    "Outlook": "Copilot in Outlook",
    "OneNote": "Copilot in OneNote",
    "Loop": "Copilot in Loop",
    "Whiteboard": "Copilot in Whiteboard",
}


def app_class_to_name(app_class: Optional[str]) -> Optional[str]:
    """Map e.g. 'IPM.SkypeTeams.Message.Copilot.Teams' → 'Copilot in Teams'."""
    if not app_class:
        return None
    suffix = app_class.rsplit(".", 1)[-1]
    return _APP_CLASS_NAMES.get(suffix, suffix)


def parse_interaction(rec: dict[str, Any]) -> dict[str, Any]:
    """
    Safely extract the fields we care about from a single Graph `aiInteraction`.

    Every nested access is guarded so a sparse/malformed record yields None
    rather than raising. NOTE: each record is ONE message — `interactionType`
    is 'userPrompt' or 'aiResponse', and the text is in `body.content`. There is
    no `mentionText`/`interactionId` field (the id is `id`).
    """
    body = rec.get("body") if isinstance(rec.get("body"), dict) else {}
    sender = rec.get("from") if isinstance(rec.get("from"), dict) else {}
    user = sender.get("user") if isinstance(sender.get("user"), dict) else {}
    app_class = rec.get("appClass")
    return {
        "id": rec.get("id"),
        "app_class": app_class,
        "app_name": app_class_to_name(app_class),
        "interaction_type": rec.get("interactionType"),
        "conversation_type": rec.get("conversationType"),
        "created": rec.get("createdDateTime"),
        "text": body.get("content"),
        "content_type": body.get("contentType"),
        "session_id": rec.get("sessionId"),
        "request_id": rec.get("requestId"),
        "user_id": user.get("id"),
        # Resources the response referenced/grounded on — the richest signal the
        # audit feed lacks. Each link: {linkUrl, displayName, linkType}.
        "links": rec.get("links") if isinstance(rec.get("links"), list) else [],
        "attachments": rec.get("attachments") if isinstance(rec.get("attachments"), list) else [],
    }


def pair_interactions(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    Collapse a flat list of `aiInteraction` messages into prompt/response pairs,
    grouped by (sessionId, requestId). Output preserves first-seen order and
    carries the shared metadata plus the user prompt and AI completion text.
    """
    groups: dict[tuple, dict[str, Any]] = {}
    order: list[tuple] = []
    for rec in records:
        p = parse_interaction(rec)
        key = (p["session_id"], p["request_id"])
        g = groups.get(key)
        if g is None:
            g = {
                "session_id": p["session_id"],
                "request_id": p["request_id"],
                "app_class": p["app_class"],
                "app_name": p["app_name"],
                "conversation_type": p["conversation_type"],
                "created": p["created"],
                "user_id": p["user_id"],
                "prompt": None,
                "completion": None,
                "links": [],
                "attachments": [],
            }
            groups[key] = g
            order.append(key)
        if p["interaction_type"] == "userPrompt":
            g["prompt"] = p["text"] or g["prompt"]
        elif p["interaction_type"] == "aiResponse":
            g["completion"] = p["text"] or g["completion"]
        # Backfill metadata from whichever message first carried it.
        g["app_class"] = g["app_class"] or p["app_class"]
        g["app_name"] = g["app_name"] or p["app_name"]
        g["conversation_type"] = g["conversation_type"] or p["conversation_type"]
        g["created"] = g["created"] or p["created"]
        g["user_id"] = g["user_id"] or p["user_id"]
        # Grounding links and attachments accumulate across the prompt/response pair.
        g["links"].extend(p["links"])
        g["attachments"].extend(p["attachments"])
    return [groups[k] for k in order]


def attachments_to_resources(attachments: list[dict[str, Any]]) -> list[Any]:
    """
    Convert Graph interaction `attachments` (files, cards, images) into
    AccessedResource records. Adaptive cards with no URL are skipped — only
    referenceable artifacts (a name or URL) become resources.
    """
    from app.services.telemetry_ingestion import AccessedResource  # pydantic; lazy
    resources: list[Any] = []
    for att in attachments or []:
        if not isinstance(att, dict):
            continue
        url = att.get("contentUrl")
        name = att.get("name")
        if not (url or name):
            continue
        resources.append(AccessedResource(
            name=name,
            type=att.get("contentType"),
            id=att.get("attachmentId"),
            url=url,
            action="attached",
        ))
    return resources


def links_to_resources(links: list[dict[str, Any]]) -> list[Any]:
    """
    Convert Graph interaction `links` into AccessedResource records so the
    referenced files/meetings/events show up in the Grounding Audit view.
    """
    from app.services.telemetry_ingestion import AccessedResource  # pydantic; lazy to keep module light
    resources: list[Any] = []
    for link in links or []:
        if not isinstance(link, dict):
            continue
        resources.append(AccessedResource(
            name=link.get("displayName"),
            type=link.get("linkType"),       # File | Meeting | Event | …
            url=link.get("linkUrl"),
            action="referenced",
        ))
    return resources


def enrich_interaction(unified: Any, pair: dict[str, Any], *, overwrite: bool = False) -> Any:
    """
    Merge a Graph prompt/response `pair` into an existing UnifiedAgentInteraction
    produced from an O365 audit event. The audit record is metadata-rich but
    text-poor; this fills in the prompt/response (and host app) the audit feed
    can't see. Existing values are preserved unless `overwrite=True`.
    """
    if pair.get("prompt") and (overwrite or not getattr(unified, "prompt", None)):
        unified.prompt = pair["prompt"]
    if pair.get("completion") and (overwrite or not getattr(unified, "completion", None)):
        unified.completion = pair["completion"]
    if pair.get("app_name") and (overwrite or not getattr(unified, "application", None)):
        unified.application = pair["app_name"]

    # Merge the referenced files/meetings/events into accessed_resources, skipping
    # any URL the audit feed already captured, so the Grounding Audit gains the
    # links the Management Activity API never exposes.
    resources = getattr(unified, "accessed_resources", None)
    if isinstance(resources, list) and (pair.get("links") or pair.get("attachments")):
        existing_urls = {getattr(r, "url", None) for r in resources}
        new_resources = links_to_resources(pair.get("links") or []) \
            + attachments_to_resources(pair.get("attachments") or [])
        for res in new_resources:
            # De-dup by URL when present; URL-less attachments (cards) always append.
            if res.url is None or res.url not in existing_urls:
                resources.append(res)
                if res.url is not None:
                    existing_urls.add(res.url)

    raw = getattr(unified, "raw", None)
    if isinstance(raw, dict):
        unified.raw = {**raw, "graph_interaction": pair}
    return unified


def _parse_created(value: Any) -> Optional[datetime]:
    """Best-effort parse of a Graph createdDateTime ISO string to an aware UTC dt."""
    if not isinstance(value, str):
        return None
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def select_pair(
    pairs: list[dict[str, Any]],
    *,
    thread_id: Optional[str] = None,
    creation_time: Optional[datetime] = None,
) -> Optional[dict[str, Any]]:
    """
    Pick the prompt/response pair that matches an O365 audit event.

    Preference order: exact sessionId == audit ThreadId; else the only pair;
    else the pair whose createdDateTime is closest to the audit CreationTime.
    Returns None when there is nothing to match.
    """
    if not pairs:
        return None
    if thread_id:
        for p in pairs:
            if p.get("session_id") == thread_id:
                return p
    if len(pairs) == 1:
        return pairs[0]
    if creation_time is not None:
        def distance(p: dict[str, Any]) -> float:
            created = _parse_created(p.get("created"))
            return abs((created - creation_time).total_seconds()) if created else float("inf")
        return min(pairs, key=distance)
    return pairs[0]

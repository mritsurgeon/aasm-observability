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
from app.services.telemetry_ingestion import normalize_eventhub, normalize_purview

log = logging.getLogger(__name__)

_tasks: list[asyncio.Task] = []
IDLE_RECHECK_SECONDS = 30
O365_POLL_SECONDS = 60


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
    while True:
        cfg = await _load_config("o365")
        if not cfg:
            await asyncio.sleep(IDLE_RECHECK_SECONDS)
            continue
        try:
            tenant = cfg["tenant_id"]
            base = f"https://manage.office.com/api/v1.0/{tenant}/activity/feed"
            async with httpx.AsyncClient(timeout=30) as http:
                token = await _o365_token(http, cfg)
                headers = {"Authorization": f"Bearer {token}"}

                # Ensure the subscription exists (idempotent — 400 if already on).
                await http.post(f"{base}/subscriptions/start",
                                params={"contentType": content_type}, headers=headers)

                start = (datetime.now(timezone.utc) - timedelta(minutes=10)).strftime("%Y-%m-%dT%H:%M:%S")
                listing = await http.get(
                    f"{base}/subscriptions/content",
                    params={"contentType": content_type, "startTime": start},
                    headers=headers,
                )
                listing.raise_for_status()
                for blob in listing.json():
                    content = await http.get(blob["contentUri"], headers=headers)
                    for event in content.json():
                        if event.get("Operation") == "CopilotInteraction":
                            await store_interaction(normalize_purview(event))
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

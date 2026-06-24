#!/usr/bin/env python3
"""
Dry-run / refinement tool for the Application Insights (KQL) integration.

The two production queries live in `app.services.pollers` (FOUNDRY_KQL,
STUDIO_KQL) and are deliberately *not* user-editable in the UI. Use this script
to iterate on them against a live App Insights resource — it prints the raw
columns/rows the query returns *and* the normalized UnifiedAgentInteraction
each row maps to — then paste the validated KQL back into pollers.py and freeze.

Auth (mirrors the integration — pick one):
    API key:   APPINSIGHTS_APP_ID, APPINSIGHTS_API_KEY
    Entra ID:  APPINSIGHTS_APP_ID, AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET

Usage:
    # run a baked-in query
    python scripts/appinsights_query.py foundry
    python scripts/appinsights_query.py studio

    # run an ad-hoc query (refine, then paste into pollers.py)
    python scripts/appinsights_query.py --kql "dependencies | take 5"
    python scripts/appinsights_query.py --kql-file my_query.kql --source studio

Run from the backend/ directory so `app` is importable.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

import httpx

from app.services.pollers import (
    FOUNDRY_KQL,
    STUDIO_KQL,
    _appinsights_headers,
    _rows_to_records,
    APPINSIGHTS_QUERY_URL,
)
from app.services.telemetry_ingestion import AgentType, normalize_app_insights

_BAKED = {"foundry": (AgentType.foundry, FOUNDRY_KQL), "studio": (AgentType.studio, STUDIO_KQL)}


def _cfg_from_env() -> dict[str, str]:
    cfg = {
        "app_id": os.getenv("APPINSIGHTS_APP_ID", ""),
        "api_key": os.getenv("APPINSIGHTS_API_KEY", ""),
        "tenant_id": os.getenv("AZURE_TENANT_ID", ""),
        "client_id": os.getenv("AZURE_CLIENT_ID", ""),
        "client_secret": os.getenv("AZURE_CLIENT_SECRET", ""),
    }
    cfg["auth_method"] = "api_key" if cfg["api_key"] else "entra"
    return cfg


async def _main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("query", nargs="?", choices=list(_BAKED), help="run a baked-in query")
    ap.add_argument("--kql", help="ad-hoc KQL string to run instead")
    ap.add_argument("--kql-file", help="read ad-hoc KQL from a file")
    ap.add_argument("--source", choices=[s.value for s in AgentType], default="foundry",
                    help="source tag for normalization of an ad-hoc query (default: foundry)")
    ap.add_argument("--limit", type=int, default=5, help="max rows to print (default: 5)")
    args = ap.parse_args()

    cfg = _cfg_from_env()
    if not cfg["app_id"]:
        print("ERROR: set APPINSIGHTS_APP_ID (the App Insights resource's Application ID).", file=sys.stderr)
        return 2

    if args.kql_file:
        with open(args.kql_file) as fh:
            kql = fh.read()
        source = AgentType(args.source)
    elif args.kql:
        kql, source = args.kql, AgentType(args.source)
    elif args.query:
        source, kql = _BAKED[args.query]
    else:
        ap.error("provide a baked-in query name, --kql, or --kql-file")
        return 2

    async with httpx.AsyncClient(timeout=60) as http:
        try:
            headers = await _appinsights_headers(http, cfg)
        except Exception as exc:
            print(f"ERROR: auth failed: {exc}", file=sys.stderr)
            return 1
        print(f"→ POST {APPINSIGHTS_QUERY_URL.format(app_id=cfg['app_id'])}  (auth: {cfg['auth_method']})")
        resp = await http.post(
            APPINSIGHTS_QUERY_URL.format(app_id=cfg["app_id"]), json={"query": kql}, headers=headers
        )
        print(f"← HTTP {resp.status_code}")
        if resp.status_code != 200:
            print(resp.text[:1000], file=sys.stderr)
            return 1
        payload = resp.json()

    cols = [c.get("name") for c in (payload.get("tables") or [{}])[0].get("columns", [])]
    records = _rows_to_records(payload)
    print(f"\ncolumns ({len(cols)}): {cols}")
    print(f"rows: {len(records)}  (showing up to {args.limit})\n")

    # Foundry rows are individual spans grouped per operation_Id into one
    # interaction-with-waterfall; everything else is one interaction per row.
    if source == AgentType.foundry:
        from app.services.telemetry_ingestion import normalize_app_insights_foundry
        interactions = normalize_app_insights_foundry(records)
        print(f"→ grouped into {len(interactions)} Foundry interaction(s)\n")
        for ix in interactions[: args.limit]:
            print("─ normalized (with span tree) ───────────────────────────")
            print(json.dumps(ix.model_dump(exclude={"raw"}), indent=2, default=str))
            print()
    else:
        for rec in records[: args.limit]:
            print("─ raw row ───────────────────────────────────────────────")
            print(json.dumps(rec, indent=2, default=str))
            ix = normalize_app_insights(rec, source=source)
            print("─ normalized ────────────────────────────────────────────")
            print(json.dumps(ix.model_dump(exclude={"raw"}), indent=2, default=str))
            print()
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))

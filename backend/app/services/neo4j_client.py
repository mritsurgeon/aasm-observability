"""
Neo4j client helpers for the interactive "constellation" force-graph.

Two concerns live here:

  * Pure mapping functions (`node_to_force`, `edge_to_force`, `to_force_graph`)
    that turn raw Neo4j records into the `{nodes, links}` payload shape that
    `react-force-graph-3d` expects on the frontend. These are pure so they can
    be unit-tested without a database (see test_neo4j_queries.py).

  * Async functions that run Cypher against the shared AsyncDriver — fetching
    the constellation and writing unified telemetry interactions into the graph.

The existing `app.graph` router (ReactFlow `{nodes, edges}`) is left untouched;
this module serves the new 3D view in parallel.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Optional

from neo4j import AsyncDriver

log = logging.getLogger(__name__)

# Relative node sizes for the force-graph — hubs (agents) render larger.
_NODE_VAL: dict[str, int] = {
    "Agent": 12,
    "Session": 6,
    "Interaction": 5,
    "Tool": 4,
    "LLMModel": 5,
    "ExternalSystem": 4,
    "Resource": 3,
    "Namespace": 3,
    "Memory": 3,
    "VectorDB": 4,
    "User": 6,
}

# "Glowing constellation" palette — saturated colors on a dark background.
_NODE_COLOR: dict[str, str] = {
    "Agent": "#60a5fa",
    "Session": "#a78bfa",
    "Interaction": "#f472b6",
    "Tool": "#fbbf24",
    "LLMModel": "#34d399",
    "ExternalSystem": "#fb923c",
    "Resource": "#22d3ee",
    "Namespace": "#c084fc",
    "Memory": "#e879f9",
    "VectorDB": "#2dd4bf",
    "User": "#93c5fd",
}


# ── Pure mapping helpers ─────────────────────────────────────────────────────────

def _node_id(node) -> str:
    return str(node.element_id)


def _primary_label(node) -> str:
    labels = list(node.labels)
    return labels[0] if labels else "Unknown"


def _display(props: dict[str, Any], label: str) -> str:
    return str(
        props.get("agent_id")
        or props.get("session_id")
        or props.get("name")
        or props.get("host")
        or props.get("user")
        or label
    )


def node_to_force(node) -> dict[str, Any]:
    """Raw Neo4j node → force-graph node dict."""
    label = _primary_label(node)
    props = dict(node)
    return {
        "id":    _node_id(node),
        "name":  _display(props, label),
        "group": label,
        "val":   _NODE_VAL.get(label, 4),
        "color": _NODE_COLOR.get(label, "#94a3b8"),
        "data":  props,
    }


def edge_to_force(source, target, rel_type: str) -> dict[str, Any]:
    """Raw Neo4j endpoints → force-graph link dict (source/target are node ids)."""
    s, t = _node_id(source), _node_id(target)
    return {
        "id":     f"{s}-{rel_type}-{t}",
        "source": s,
        "target": t,
        "type":   rel_type,
    }


def to_force_graph(nodes: dict[str, dict], links: list[dict]) -> dict[str, Any]:
    """Assemble the final `{nodes, links, counts}` payload, de-duplicating links."""
    seen: set[tuple] = set()
    unique: list[dict] = []
    node_ids = set(nodes.keys())
    for link in links:
        key = (link["source"], link["target"], link["type"])
        if key in seen:
            continue
        # Drop dangling links whose endpoints aren't in the node set.
        if link["source"] not in node_ids or link["target"] not in node_ids:
            continue
        seen.add(key)
        unique.append(link)
    return {
        "nodes":  list(nodes.values()),
        "links":  unique,
        "counts": {"nodes": len(nodes), "links": len(unique)},
    }


# ── Async graph queries ──────────────────────────────────────────────────────────

async def fetch_force_graph(driver: AsyncDriver, limit: int = 500) -> dict[str, Any]:
    """
    Pull the full agent → session → resource graph and shape it for the 3D view.
    Returns `{nodes, links, counts}`; `{error}` if Neo4j is unavailable.
    """
    if not driver:
        return {"nodes": [], "links": [], "counts": {"nodes": 0, "links": 0}, "error": "Neo4j unavailable"}

    nodes: dict[str, dict] = {}
    links: list[dict] = []

    # Each pattern is (cypher, source_key, target_key, rel_type).
    patterns = [
        ("MATCH (a:Agent)-[:RUNS]->(s:Session) RETURN a AS src, s AS dst LIMIT $limit", "RUNS"),
        ("MATCH (s:Session)-[:CALLS]->(t:Tool) RETURN s AS src, t AS dst LIMIT $limit", "CALLS"),
        ("MATCH (t:Tool)-[:IN_NAMESPACE]->(n:Namespace) RETURN t AS src, n AS dst LIMIT $limit", "IN_NAMESPACE"),
        ("MATCH (s:Session)-[:CALLS]->(m:LLMModel) RETURN s AS src, m AS dst LIMIT $limit", "CALLS"),
        ("MATCH (s:Session)-[:CONNECTS_TO]->(e:ExternalSystem) RETURN s AS src, e AS dst LIMIT $limit", "CONNECTS_TO"),
        ("MATCH (s:Session)-[:WRITES]->(mem:Memory) RETURN s AS src, mem AS dst LIMIT $limit", "WRITES"),
        ("MATCH (s:Session)-[:QUERIES]->(v:VectorDB) RETURN s AS src, v AS dst LIMIT $limit", "QUERIES"),
        # Unified telemetry overlay
        ("MATCH (a:Agent)-[:HANDLED]->(i:Interaction) RETURN a AS src, i AS dst LIMIT $limit", "HANDLED"),
        ("MATCH (i:Interaction)-[:INVOKED]->(t:Tool) RETURN i AS src, t AS dst LIMIT $limit", "INVOKED"),
        ("MATCH (i:Interaction)-[:GROUNDED_ON]->(r:Resource) RETURN i AS src, r AS dst LIMIT $limit", "GROUNDED_ON"),
        ("MATCH (u:User)-[:INITIATED]->(i:Interaction) RETURN u AS src, i AS dst LIMIT $limit", "INITIATED"),
    ]

    async with driver.session() as session:
        for cypher, rel_type in patterns:
            try:
                res = await session.run(cypher, limit=limit)
                async for record in res:
                    src, dst = record["src"], record["dst"]
                    if src is None or dst is None:
                        continue
                    nodes.setdefault(_node_id(src), node_to_force(src))
                    nodes.setdefault(_node_id(dst), node_to_force(dst))
                    links.append(edge_to_force(src, dst, rel_type))
            except Exception as exc:  # missing label/rel is fine — overlay may be empty
                log.debug("force-graph pattern skipped (%s): %s", rel_type, exc)

    return to_force_graph(nodes, links)


async def write_interaction(driver: AsyncDriver, interaction) -> None:
    """
    Best-effort write of a UnifiedAgentInteraction into the graph:

        (Agent)-[:HANDLED]->(Interaction)-[:INVOKED]->(Tool)
        (User)-[:INITIATED]->(Interaction)-[:GROUNDED_ON]->(Resource)

    Mirrors the best-effort pattern in app.ingest — failures are logged, never
    raised, so telemetry ingestion still succeeds when the graph DB is down.
    """
    if not driver:
        return
    try:
        async with driver.session() as s:
            await s.run(
                """
                MERGE (a:Agent {agent_id: $agent_id})
                  ON CREATE SET a.name = $agent_name
                SET a.source = $source, a.last_seen = $timestamp
                MERGE (i:Interaction {interaction_id: $interaction_id})
                SET i.source = $source, i.timestamp = $timestamp,
                    i.model = $model, i.status = $status,
                    i.operation = $operation, i.latency_ms = $latency_ms,
                    i.total_tokens = $total_tokens
                MERGE (a)-[:HANDLED]->(i)
                FOREACH (_ IN CASE WHEN $user IS NULL THEN [] ELSE [1] END |
                    MERGE (u:User {user: $user})
                    MERGE (u)-[:INITIATED]->(i)
                )
                """,
                agent_id=interaction.agent_id or interaction.agent_name,
                agent_name=interaction.agent_name,
                source=interaction.source.value,
                interaction_id=interaction.interaction_id,
                timestamp=interaction.timestamp.isoformat(),
                model=interaction.model,
                status=interaction.status,
                operation=interaction.operation,
                latency_ms=interaction.latency_ms,
                total_tokens=interaction.total_tokens,
                user=interaction.user,
            )

            for tool in interaction.tools:
                await s.run(
                    """
                    MATCH (i:Interaction {interaction_id: $interaction_id})
                    MERGE (t:Tool {name: $name})
                    SET t.server = $server, t.last_status = $status
                    MERGE (i)-[:INVOKED {latency_ms: $latency_ms, status: $status}]->(t)
                    """,
                    interaction_id=interaction.interaction_id,
                    name=tool.name,
                    server=tool.server,
                    status=tool.status,
                    latency_ms=tool.latency_ms,
                )

            for res in interaction.accessed_resources:
                if not (res.name or res.id):
                    continue
                await s.run(
                    """
                    MATCH (i:Interaction {interaction_id: $interaction_id})
                    MERGE (r:Resource {key: $key})
                    SET r.name = $name, r.type = $type, r.url = $url,
                        r.sensitivity_label = $sensitivity
                    MERGE (i)-[:GROUNDED_ON]->(r)
                    """,
                    interaction_id=interaction.interaction_id,
                    key=res.id or res.name,
                    name=res.name,
                    type=res.type,
                    url=res.url,
                    sensitivity=res.sensitivity_label,
                )
    except Exception as exc:
        log.warning("Neo4j interaction write failed (%s): %s", interaction.interaction_id, exc)

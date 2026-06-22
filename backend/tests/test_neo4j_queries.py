"""
Epic 1 — Neo4j force-graph mapping tests.

Verifies the pure mapping helpers in app.services.neo4j_client produce the
`{nodes, links}` shape react-force-graph-3d expects, and that the interaction
writer issues the right Cypher (all Neo4j calls mocked).
"""
import pytest
from unittest.mock import AsyncMock, MagicMock, patch

from app.services import neo4j_client
from app.services.telemetry_ingestion import (
    AgentType, UnifiedAgentInteraction, ToolInvocation, AccessedResource,
)


# ── fakes (mirror the style in test_graph.py) ─────────────────────────────────

def _fake_node(label: str, props: dict, eid: str):
    node = MagicMock()
    node.element_id = eid
    node.labels = {label}
    node.__iter__ = lambda self: iter(props.items())
    node.__getitem__ = lambda self, k: props[k]
    node.keys = lambda: list(props.keys())
    return node


def _fake_record(**kwargs):
    rec = MagicMock()
    rec.__getitem__ = lambda self, k: kwargs.get(k)
    return rec


class FakeResult:
    def __init__(self, records):
        self._records = records

    def __aiter__(self):
        return self._iter()

    async def _iter(self):
        for r in self._records:
            yield r


# ── pure mapping ──────────────────────────────────────────────────────────────

def test_node_to_force_shape():
    node = _fake_node("Agent", {"agent_id": "a1", "name": "Researcher"}, "4:agent:1")
    fg = neo4j_client.node_to_force(node)
    assert fg["id"] == "4:agent:1"
    assert fg["name"] == "a1"           # agent_id wins for display
    assert fg["group"] == "Agent"
    assert fg["val"] == 12              # agent is a large hub
    assert fg["color"].startswith("#")
    assert fg["data"]["name"] == "Researcher"


def test_edge_to_force_uses_element_ids():
    a = _fake_node("Agent", {"agent_id": "a1"}, "4:agent:1")
    s = _fake_node("Session", {"session_id": "s1"}, "4:session:1")
    link = neo4j_client.edge_to_force(a, s, "RUNS")
    assert link == {
        "id": "4:agent:1-RUNS-4:session:1",
        "source": "4:agent:1", "target": "4:session:1", "type": "RUNS",
    }


def test_to_force_graph_dedupes_and_drops_dangling():
    nodes = {"n1": {"id": "n1"}, "n2": {"id": "n2"}}
    links = [
        {"source": "n1", "target": "n2", "type": "RUNS"},
        {"source": "n1", "target": "n2", "type": "RUNS"},   # duplicate
        {"source": "n1", "target": "ghost", "type": "CALLS"},  # dangling
    ]
    out = neo4j_client.to_force_graph(nodes, links)
    assert out["counts"]["nodes"] == 2
    assert out["counts"]["links"] == 1
    assert out["links"][0]["type"] == "RUNS"


# ── fetch_force_graph ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_fetch_force_graph_unavailable():
    out = await neo4j_client.fetch_force_graph(None)
    assert out["nodes"] == []
    assert out["links"] == []
    assert "error" in out


@pytest.mark.asyncio
async def test_fetch_force_graph_builds_nodes_links():
    a = _fake_node("Agent", {"agent_id": "a1"}, "4:agent:1")
    s = _fake_node("Session", {"session_id": "s1"}, "4:session:1")

    mock_session = AsyncMock()
    mock_driver = MagicMock()
    mock_driver.session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
    mock_driver.session.return_value.__aexit__ = AsyncMock(return_value=False)

    # First pattern (RUNS) returns one record; all others empty.
    results = [FakeResult([_fake_record(src=a, dst=s)])] + [FakeResult([]) for _ in range(10)]
    mock_session.run.side_effect = results

    out = await neo4j_client.fetch_force_graph(mock_driver, limit=10)
    assert out["counts"]["nodes"] == 2
    assert out["counts"]["links"] == 1
    assert out["links"][0]["type"] == "RUNS"


# ── write_interaction ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_write_interaction_noop_without_driver():
    ix = UnifiedAgentInteraction(source=AgentType.custom, agent_name="x")
    await neo4j_client.write_interaction(None, ix)  # must not raise


@pytest.mark.asyncio
async def test_write_interaction_runs_cypher_for_tools_and_resources():
    mock_session = AsyncMock()
    mock_driver = MagicMock()
    mock_driver.session.return_value.__aenter__ = AsyncMock(return_value=mock_session)
    mock_driver.session.return_value.__aexit__ = AsyncMock(return_value=False)

    ix = UnifiedAgentInteraction(
        source=AgentType.m365, agent_name="M365 Copilot", agent_id="copilot",
        user="alice@contoso.com",
        tools=[ToolInvocation(name="search", status="ok")],
        accessed_resources=[AccessedResource(name="Q3.docx", type="SharePoint")],
    )
    await neo4j_client.write_interaction(mock_driver, ix)

    # base interaction + 1 tool + 1 resource = 3 cypher runs
    assert mock_session.run.await_count == 3
    first_cypher = mock_session.run.await_args_list[0].args[0]
    assert "MERGE (a:Agent" in first_cypher
    assert "HANDLED" in first_cypher


@pytest.mark.asyncio
async def test_write_interaction_swallows_errors():
    mock_driver = MagicMock()
    mock_driver.session.side_effect = RuntimeError("db down")
    ix = UnifiedAgentInteraction(source=AgentType.custom, agent_name="x")
    await neo4j_client.write_interaction(mock_driver, ix)  # logged, not raised

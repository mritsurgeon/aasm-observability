"use client";

// ── Command Center (macro zoom) ───────────────────────────────────────────────
// "Is anything wrong across my estate right now?" A real multi-panel dashboard:
// every panel has a fixed height and scrolls internally, so the page doesn't grow
// without bound. The AI Agents panel keeps Copilot/Foundry/M365 agents visible
// (they aren't session-risk-scored), alongside the security-risk hot-list.

import { useEffect, useState } from "react";
import { api, type WsEvent, type ToolNamespace } from "@/lib/api";
import { StatCard } from "@/components/StatCard";
import { ClientTime } from "@/components/ClientTime";
import { EmptyState, EventDetail, Panel, streamChip, streamOp } from "@/components/shared";
import { RiskView } from "@/components/views/RiskView";
import { AgentsPanel } from "@/components/views/AgentsPanel";
import { MemoryHealthSummary } from "@/components/views/MemoryMonitor";
import { ThreatSummary } from "@/components/views/ThreatCenter";
import { RiskHeatmap } from "@/components/RiskHeatmap";

// Estate-wide tool inventory body (header supplied by the surrounding Panel).
function ToolInventoryBody() {
  const [namespaces, setNamespaces] = useState<ToolNamespace[]>([]);
  useEffect(() => { api.toolNamespaces().then(setNamespaces).catch(() => {}); }, []);

  if (namespaces.length === 0)
    return <div className="text-gray-500 text-sm p-6 italic">No tools observed yet.</div>;
  const top = [...namespaces].sort((a, b) => b.total_calls - a.total_calls);

  return (
    <div className="divide-y divide-gray-800">
      {top.map((ns) => (
        <div key={ns.namespace} className="px-4 py-2 flex items-center gap-3 text-xs">
          <span className="text-purple-400 font-mono truncate flex-1">{ns.namespace}</span>
          <span className="text-gray-500">{ns.tool_count} tools</span>
          <span className="text-yellow-400 font-mono">{ns.total_calls.toLocaleString()} calls</span>
          {ns.total_errors > 0 && <span className="text-red-400">{(ns.error_rate * 100).toFixed(0)}% err</span>}
        </div>
      ))}
    </div>
  );
}

export function CommandCenter({
  events, connected, loading,
}: { events: WsEvent[]; connected: boolean; loading: boolean }) {
  const [selectedEvent, setSelectedEvent] = useState<WsEvent | null>(null);
  const [activeFilter, setActiveFilter]   = useState<string | null>(null);

  // All-time estate totals (the live-event buffer is too small/biased for KPIs).
  const [totals, setTotals] = useState<{
    agents: number; interactions: number; toolCalls: number; sessions: number;
  } | null>(null);

  useEffect(() => {
    Promise.all([api.telemetryAgents(), api.toolNamespaces(), api.riskSessions(50)])
      .then(([ag, ns, rs]) => setTotals({
        agents:       new Set(ag.agents.map((a) => a.agent_name)).size,
        interactions: ag.agents.reduce((s, a) => s + a.count, 0),
        toolCalls:    ns.reduce((s, n) => s + n.total_calls, 0),
        sessions:     rs.summary.total,
      }))
      .catch(() => {});
    // Refresh totals roughly every 25 new events rather than on every WS tick.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [Math.floor(events.length / 25)]);

  const filteredEvents = activeFilter ? events.filter((e) => e.type === activeFilter) : events;

  // Only show onboarding when the WHOLE estate is empty — not merely when the live
  // event buffer is momentarily empty (panels below each fetch their own data).
  const estateEmpty = totals !== null && totals.agents === 0 && totals.toolCalls === 0
    && totals.sessions === 0 && events.length === 0;

  if (loading && totals === null) return (
    <div className="flex items-center justify-center h-40 gap-2 text-gray-500 text-sm">
      <span className="animate-spin text-blue-400">⟳</span> Loading dashboard…
    </div>
  );
  if (estateEmpty) return <EmptyState />;

  return (
    <div className="space-y-4">
      {/* KPIs — all-time estate totals */}
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4">
        <StatCard label="Active Agents" value={totals?.agents ?? 0}       accent="blue" />
        <StatCard label="Sessions"      value={totals?.sessions ?? 0}     accent="blue" />
        <StatCard label="Tool Calls"    value={totals?.toolCalls ?? 0}    accent="yellow" />
        <StatCard label="Interactions"  value={totals?.interactions ?? 0} accent="green" />
      </div>

      {/* Primary row: agents (incl. Copilot) + security risk */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-4 h-[460px]">
        <Panel title="AI Agents" subtitle="Foundry · Studio · M365 · Custom" className="h-full">
          <AgentsPanel />
        </Panel>
        <Panel title="Security Risk" subtitle="click a session to investigate" className="h-full" bodyClassName="p-3">
          <RiskView />
        </Panel>
      </div>

      {/* Secondary row: prompt threats + memory health + tool inventory */}
      <div className="grid grid-cols-1 lg:grid-cols-3 gap-4 h-[300px]">
        <Panel title="Prompt Threats" subtitle="jailbreak · exfil · destroy" className="h-full">
          <ThreatSummary />
        </Panel>
        <Panel title="Memory Health" subtitle="poisoning · drift" className="h-full">
          <MemoryHealthSummary />
        </Panel>
        <Panel title="Tool Inventory" className="h-full">
          <ToolInventoryBody />
        </Panel>
      </div>

      {/* Activity heatmap */}
      <Panel title="Activity Heatmap" className="h-[320px]" bodyClassName="p-4">
        <RiskHeatmap eventCount={events.length} events={events} />
      </Panel>

      {/* Live event stream */}
      <Panel
        title="Live Event Stream"
        subtitle={<span className="flex items-center gap-1.5"><span className={`w-2 h-2 rounded-full ${connected ? "bg-green-400 animate-pulse" : "bg-gray-500"}`} /> click a row for details</span>}
        className="h-[380px]"
        action={
          <span className="text-xs text-gray-500">
            {filteredEvents.length}{activeFilter ? ` ${activeFilter}` : ""} events
            {activeFilter && (
              <button className="ml-2 text-blue-400 hover:underline font-mono" onClick={() => setActiveFilter(null)}>clear ×</button>
            )}
          </span>
        }
      >
        <div className="divide-y divide-gray-800">
          {filteredEvents.length === 0 && (
            <div className="text-gray-500 text-sm p-6 text-center italic">No recent events in the live buffer.</div>
          )}
          {[...filteredEvents].reverse().slice(0, 150).map((ev, i) => {
            const hasError   = !!(ev.data?.metadata as Record<string, unknown>)?.error;
            const isSelected = selectedEvent === ev;
            const chip       = streamChip(ev);
            return (
              <button
                key={i}
                onClick={() => setSelectedEvent(isSelected ? null : ev)}
                className={`w-full px-4 py-2 flex items-center gap-3 text-xs text-left transition-colors ${
                  isSelected ? "bg-gray-700/60" : "hover:bg-gray-800/60"
                }`}
              >
                <span className={`font-mono font-semibold text-[10px] uppercase tracking-wide px-1.5 py-0.5 rounded border w-[4.5rem] flex-shrink-0 text-center truncate ${chip.cls}`}>
                  {chip.label}
                </span>
                <span className="text-gray-200 font-mono flex-1 truncate">{streamOp(ev)}</span>
                {hasError && <span className="text-red-500 text-[10px] flex-shrink-0">ERR</span>}
                <span className="text-gray-500 font-mono flex-shrink-0 hidden sm:block truncate max-w-[10rem]">
                  {(ev.data?.agent_id as string)?.slice(0, 22)}
                </span>
                <span className="text-gray-700 flex-shrink-0 font-mono"><ClientTime date={ev.timestamp} /></span>
              </button>
            );
          })}
        </div>
      </Panel>

      {selectedEvent && <EventDetail event={selectedEvent} onClose={() => setSelectedEvent(null)} />}
    </div>
  );
}

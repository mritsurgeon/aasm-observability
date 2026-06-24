"use client";

// ── AI Agents panel ───────────────────────────────────────────────────────────
// Estate-wide view of every agent the telemetry pipeline has seen — Foundry,
// Copilot Studio, M365 Copilot, and custom SDK. This is what keeps Copilot/Foundry
// agents visible on the home dashboard even though they aren't session-risk-scored.
// A click drills into Investigate focused on that agent (with a source hint so the
// right sub-view opens).

import { useEffect, useState } from "react";
import { api, type TelemetryAgent, type AgentSource } from "@/lib/api";
import { useNavigation } from "@/lib/navigation";

const SOURCE_META: Record<AgentSource, { label: string; cls: string; dot: string }> = {
  foundry: { label: "Foundry", cls: "text-blue-300 border-blue-500/40 bg-blue-500/10",       dot: "bg-blue-400" },
  studio:  { label: "Studio",  cls: "text-purple-300 border-purple-500/40 bg-purple-500/10", dot: "bg-purple-400" },
  m365:    { label: "M365",    cls: "text-orange-300 border-orange-500/40 bg-orange-500/10", dot: "bg-orange-400" },
  custom:  { label: "Custom",  cls: "text-emerald-300 border-emerald-500/40 bg-emerald-500/10", dot: "bg-emerald-400" },
};

const SOURCE_ORDER: AgentSource[] = ["foundry", "studio", "m365", "custom"];

export function AgentsPanel() {
  const { drillTo } = useNavigation();
  const [agents, setAgents]   = useState<TelemetryAgent[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError]     = useState<string | null>(null);

  useEffect(() => {
    api.telemetryAgents()
      .then((d) => setAgents(d.agents))
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false));
  }, []);

  if (loading) return (
    <div className="text-gray-500 text-sm p-6 flex gap-2">
      <span className="animate-spin text-blue-400">⟳</span> Loading agents…
    </div>
  );
  if (error) return <div className="text-red-400 text-sm p-4">{error}</div>;
  if (agents.length === 0)
    return <div className="text-gray-500 text-sm p-6 italic">No agents observed yet.</div>;

  const bySource = SOURCE_ORDER
    .map((src) => ({ src, list: agents.filter((a) => a.source === src) }))
    .filter((g) => g.list.length > 0);

  return (
    <div className="divide-y divide-gray-800">
      {bySource.map(({ src, list }) => {
        const meta = SOURCE_META[src];
        const total = list.reduce((s, a) => s + a.count, 0);
        return (
          <div key={src}>
            <div className="sticky top-0 z-10 bg-gray-900/95 backdrop-blur px-4 py-1.5 flex items-center gap-2 border-b border-gray-800">
              <span className={`w-2 h-2 rounded-full ${meta.dot}`} />
              <span className="text-xs font-semibold text-gray-300">{meta.label}</span>
              <span className="text-[10px] text-gray-500">{list.length} agents</span>
              <span className="ml-auto text-[10px] text-gray-500 font-mono">{total.toLocaleString()} interactions</span>
            </div>
            {list
              .sort((a, b) => b.count - a.count)
              .map((a) => (
                <button
                  key={`${src}:${a.agent_name}`}
                  onClick={() => drillTo({ kind: "agent", id: a.agent_name, label: a.agent_name, source: src })}
                  className="w-full px-4 py-2 flex items-center gap-3 text-xs text-left hover:bg-gray-800/60 transition-colors"
                >
                  <span className={`px-1.5 py-0.5 rounded border text-[9px] font-mono ${meta.cls}`}>{meta.label}</span>
                  <span className="text-gray-200 font-mono flex-1 truncate">{a.agent_name}</span>
                  <span className="text-gray-500 font-mono">{a.count.toLocaleString()}</span>
                  <span className="text-blue-400">→</span>
                </button>
              ))}
          </div>
        );
      })}
    </div>
  );
}

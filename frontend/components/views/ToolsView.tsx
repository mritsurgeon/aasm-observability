"use client";

// ── Tools view ────────────────────────────────────────────────────────────────
// Two roles in the new IA: estate-wide registry inventory (Command Center) and a
// hunt pivot scoped to one agent (Investigate, pass `agentId`). When scoped, only
// namespaces/tools the focused agent actually touched are shown.

import { useEffect, useMemo, useState } from "react";
import { api, type ToolEntry, type ToolNamespace, type EventRecord } from "@/lib/api";
import { EmptyState } from "@/components/shared";

function ToolDetail({ tool, events }: { tool: ToolEntry; events: EventRecord[] }) {
  const toolEvs    = events.filter((e) => e.name === tool.name);
  const successPct  = tool.call_count > 0 ? ((tool.call_count - tool.error_count) / tool.call_count) * 100 : 100;
  const durSamples  = toolEvs.map((e) => e.metadata.duration_ms as number).filter((d) => typeof d === "number" && d > 0);
  const avgLatency  = durSamples.length > 0 ? durSamples.reduce((s, d) => s + d, 0) / durSamples.length : null;
  const barColor    = successPct >= 90 ? "bg-green-500" : successPct >= 70 ? "bg-yellow-500" : "bg-red-500";
  const textColor   = successPct >= 90 ? "text-green-400" : successPct >= 70 ? "text-yellow-400" : "text-red-400";

  return (
    <div className="px-4 py-3 bg-gray-800/40 border-t border-gray-700/50 space-y-3">
      <div>
        <div className="flex justify-between text-[10px] mb-1">
          <span className="text-gray-500">Success rate</span>
          <span className={textColor}>{successPct.toFixed(1)}%</span>
        </div>
        <div className="h-1.5 rounded-full bg-gray-700">
          <div className={`h-full rounded-full transition-all ${barColor}`} style={{ width: `${successPct}%` }} />
        </div>
      </div>

      {avgLatency !== null && (
        <div className="flex gap-4 text-[10px]">
          <span className="text-gray-500">Avg latency</span>
          <span className="text-gray-300 font-mono">
            {avgLatency < 1000 ? `${avgLatency.toFixed(0)} ms` : `${(avgLatency / 1000).toFixed(2)} s`}
          </span>
        </div>
      )}

      {toolEvs.length > 0 ? (
        <div>
          <p className="text-[10px] text-gray-500 uppercase tracking-wide mb-1.5">Latest executions</p>
          <div className="space-y-1.5">
            {toolEvs.slice(0, 3).map((ev) => {
              const err = ev.metadata.error;
              const inp = ev.metadata.input;
              const out = ev.metadata.output;
              const dur = ev.metadata.duration_ms as number | undefined;
              return (
                <div key={ev.id} className="bg-gray-900 border border-gray-700/50 rounded p-2 text-[10px]">
                  <div className="flex items-center gap-3 mb-1">
                    <span className={err ? "text-red-400" : "text-green-400"}>{err ? "✗ failed" : "✓ success"}</span>
                    {dur && <span className="text-gray-600 font-mono">{dur} ms</span>}
                    <span className="text-gray-700 ml-auto font-mono">{new Date(ev.timestamp).toLocaleTimeString()}</span>
                  </div>
                  {inp && (
                    <div className="text-gray-500">
                      <span className="text-gray-600">in: </span>
                      <span className="text-gray-300 font-mono break-all">{String(inp).slice(0, 120)}{String(inp).length > 120 ? "…" : ""}</span>
                    </div>
                  )}
                  {out && (
                    <div className="text-gray-500 mt-0.5">
                      <span className="text-gray-600">out: </span>
                      <span className="text-gray-400 font-mono break-all">{String(out).slice(0, 120)}{String(out).length > 120 ? "…" : ""}</span>
                    </div>
                  )}
                  {err && <div className="text-red-400 mt-0.5 font-mono">err: {String(err).slice(0, 100)}</div>}
                </div>
              );
            })}
          </div>
        </div>
      ) : (
        <p className="text-[10px] text-gray-600 italic">No recent execution records found.</p>
      )}
    </div>
  );
}

export function ToolsView({ agentId }: { agentId?: string }) {
  const [namespaces, setNamespaces]   = useState<ToolNamespace[]>([]);
  const [registry, setRegistry]       = useState<Record<string, ToolEntry[]>>({});
  const [openNs, setOpenNs]           = useState<string | null>(null);
  const [openTool, setOpenTool]       = useState<string | null>(null);
  const [loading, setLoading]         = useState(true);
  const [error, setError]             = useState<string | null>(null);
  const [toolEvents, setToolEvents]   = useState<EventRecord[]>([]);
  const [toolEventsLoaded, setToolEventsLoaded] = useState(false);

  useEffect(() => {
    Promise.all([api.toolNamespaces(), api.toolRegistry()])
      .then(([ns, reg]) => { setNamespaces(ns); setRegistry(reg.namespaces); })
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false));
  }, []);

  useEffect(() => {
    if (!openNs || toolEventsLoaded) return;
    api.queryEvents({ type: "tool_call", agent_id: agentId, limit: 200 })
      .then(setToolEvents)
      .catch(() => {})
      .finally(() => setToolEventsLoaded(true));
  }, [openNs, toolEventsLoaded, agentId]);

  // When scoped to an agent, keep only tools that agent touched, and drop now-empty namespaces.
  const scopedNamespaces = useMemo(() => {
    if (!agentId) return namespaces;
    return namespaces.filter((ns) => (registry[ns.namespace] || []).some((t) => t.agents.includes(agentId)));
  }, [namespaces, registry, agentId]);

  const scopedTools = (nsName: string) => {
    const tools = registry[nsName] || [];
    return agentId ? tools.filter((t) => t.agents.includes(agentId)) : tools;
  };

  if (loading) return <div className="text-gray-500 text-sm p-8">Loading tool registry…</div>;
  if (error)   return <div className="text-red-400 text-sm p-8">{error}</div>;
  if (scopedNamespaces.length === 0) {
    return agentId
      ? <div className="text-gray-500 text-sm p-8 italic">This agent has no recorded tool calls.</div>
      : <EmptyState />;
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-end">
        <span className="text-xs text-gray-500">
          {scopedNamespaces.reduce((s, n) => s + scopedTools(n.namespace).length, 0)} tools · {scopedNamespaces.length} namespaces
          {agentId ? " · scoped" : ""}
        </span>
      </div>

      <div className="space-y-2">
        {scopedNamespaces.map((ns) => {
          const tools  = scopedTools(ns.namespace);
          const isOpen = openNs === ns.namespace;
          return (
            <div key={ns.namespace} className="bg-gray-900 border border-gray-700 rounded-lg overflow-hidden">
              <button
                onClick={() => setOpenNs(isOpen ? null : ns.namespace)}
                className="w-full px-4 py-3 flex items-center gap-4 text-left hover:bg-gray-800/50 transition-colors"
              >
                <span className="text-purple-400 font-mono font-semibold w-32 truncate">{ns.namespace}</span>
                <span className="text-xs text-gray-500">{tools.length} tools</span>
                <span className="text-xs text-yellow-400">{ns.total_calls.toLocaleString()} calls</span>
                {ns.total_errors > 0 && (
                  <span className="text-xs text-red-400">{ns.total_errors} errors ({(ns.error_rate * 100).toFixed(1)}%)</span>
                )}
                <span className="ml-auto text-gray-600 text-xs">{isOpen ? "▲" : "▼"}</span>
              </button>

              {isOpen && (
                <div className="border-t border-gray-700 divide-y divide-gray-800">
                  {tools.map((t) => {
                    const toolKey    = `${ns.namespace}::${t.name}`;
                    const isToolOpen = openTool === toolKey;
                    const successPct = t.call_count > 0 ? ((t.call_count - t.error_count) / t.call_count) * 100 : 100;
                    const badgeColor = successPct >= 90 ? "bg-green-900 text-green-400 border-green-800"
                      : successPct >= 70 ? "bg-yellow-900 text-yellow-400 border-yellow-800"
                      : "bg-red-900 text-red-400 border-red-800";
                    return (
                      <div key={t.name}>
                        <button
                          onClick={() => setOpenTool(isToolOpen ? null : toolKey)}
                          className={`w-full px-4 py-2.5 flex items-center gap-4 text-xs text-left transition-colors ${
                            isToolOpen ? "bg-gray-800/60" : "hover:bg-gray-800/30"
                          }`}
                        >
                          <span className="font-mono text-yellow-300 flex-1 truncate">{t.name}</span>
                          <span className={`px-1.5 py-0.5 rounded border text-[10px] font-mono ${badgeColor}`}>{successPct.toFixed(0)}% ok</span>
                          <span className="text-gray-500">{t.call_count} calls</span>
                          {t.error_count > 0 && <span className="text-red-400">{t.error_count} err</span>}
                          <span className="text-gray-600 hidden md:block">
                            {t.agents.slice(0, 2).join(", ")}{t.agents.length > 2 ? ` +${t.agents.length - 2}` : ""}
                          </span>
                          {t.last_seen && (
                            <span className="text-gray-700 hidden lg:block font-mono">{new Date(t.last_seen).toLocaleTimeString()}</span>
                          )}
                          <span className="text-gray-600 flex-shrink-0">{isToolOpen ? "▲" : "▼"}</span>
                        </button>
                        {isToolOpen && <ToolDetail tool={t} events={toolEvents} />}
                      </div>
                    );
                  })}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

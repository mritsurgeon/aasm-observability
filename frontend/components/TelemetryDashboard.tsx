"use client";

/**
 * Unified Telemetry dashboard (Epic 2).
 *
 * One global filter (Agent Type + Agent Name) drives four views:
 *   • Interactions   — unified feed across Foundry / Studio / Custom / M365
 *   • Trace Inspector — waterfall of an interaction's OTel spans + tool calls
 *   • Tool Matrix     — external API / MCP-server utilization vs latency/failures
 *   • Grounding Audit — M365 data resources accessed, with sensitivity labels
 *
 * Prompt / completion text is masked unless the viewer reveals it; revealing is
 * gated on the Security_Admin role (simulated here until auth is wired in).
 */

import { useCallback, useEffect, useMemo, useState } from "react";
import { ClientTime } from "@/components/ClientTime";
import {
  api, AgentSource, UnifiedInteraction, TelemetryAgent, ToolMatrixRow, TraceSpan,
} from "@/lib/api";

type View = "feed" | "matrix" | "grounding";

const SOURCE_META: Record<AgentSource, { label: string; color: string }> = {
  foundry: { label: "Foundry", color: "text-blue-400" },
  studio:  { label: "Studio",  color: "text-purple-400" },
  custom:  { label: "Custom",  color: "text-emerald-400" },
  m365:    { label: "M365",    color: "text-orange-400" },
};

const KIND_COLOR: Record<string, string> = {
  agent: "#60a5fa", llm: "#34d399", tool: "#fbbf24",
  retrieval: "#22d3ee", internal: "#94a3b8",
};

function SourceBadge({ source }: { source: AgentSource }) {
  const m = SOURCE_META[source] ?? { label: source, color: "text-gray-400" };
  return <span className={`px-1.5 py-0.5 rounded border border-gray-700 bg-gray-800 text-[10px] font-mono ${m.color}`}>{m.label}</span>;
}

// ── Trace Inspector (waterfall) ────────────────────────────────────────────────
function Waterfall({ spans }: { spans: TraceSpan[] }) {
  if (!spans?.length) return <p className="text-[11px] text-gray-600 italic">No OTel spans on this interaction.</p>;

  const starts = spans.map((s) => new Date(s.start_time).getTime());
  const ends   = spans.map((s) => (s.end_time ? new Date(s.end_time).getTime() : new Date(s.start_time).getTime()));
  const t0 = Math.min(...starts);
  const t1 = Math.max(...ends);
  const span = Math.max(t1 - t0, 1);

  // depth via parent chain
  const byId = new Map(spans.map((s) => [s.span_id, s]));
  const depthOf = (s: TraceSpan): number => {
    let d = 0, cur = s;
    while (cur.parent_span_id && byId.has(cur.parent_span_id) && d < 12) {
      cur = byId.get(cur.parent_span_id)!; d++;
    }
    return d;
  };
  const ordered = [...spans].sort((a, b) => new Date(a.start_time).getTime() - new Date(b.start_time).getTime());

  return (
    <div className="space-y-1">
      {ordered.map((s) => {
        const start = new Date(s.start_time).getTime();
        const end   = s.end_time ? new Date(s.end_time).getTime() : start;
        const left  = ((start - t0) / span) * 100;
        const width = Math.max(((end - start) / span) * 100, 0.8);
        const color = KIND_COLOR[s.kind] ?? KIND_COLOR.internal;
        return (
          <div key={s.span_id} className="flex items-center gap-2 text-[10px]">
            <span className="w-40 truncate font-mono text-gray-400" style={{ paddingLeft: depthOf(s) * 10 }} title={s.name}>
              {s.kind === "tool" ? "🔧" : s.kind === "llm" ? "🧠" : "•"} {s.name}
            </span>
            <div className="relative flex-1 h-3.5 bg-gray-800/60 rounded">
              <div
                className="absolute h-full rounded"
                style={{ left: `${left}%`, width: `${width}%`, background: color, opacity: s.status === "error" ? 1 : 0.85, boxShadow: s.status === "error" ? "0 0 0 1px #ef4444" : undefined }}
                title={`${s.name} · ${s.duration_ms?.toFixed(0) ?? "?"}ms · ${s.status}`}
              />
            </div>
            <span className="w-14 text-right font-mono text-gray-500">
              {s.duration_ms != null ? `${s.duration_ms.toFixed(0)}ms` : "—"}
            </span>
          </div>
        );
      })}
    </div>
  );
}

// ── Interaction detail ─────────────────────────────────────────────────────────
function InteractionDetail({ id, reveal }: { id: string; reveal: boolean }) {
  const [ix, setIx] = useState<UnifiedInteraction | null>(null);
  useEffect(() => {
    let live = true;
    api.telemetryInteraction(id, reveal).then((d) => { if (live) setIx(d); }).catch(() => {});
    return () => { live = false; };
  }, [id, reveal]);

  if (!ix) return <div className="text-[11px] text-gray-500 p-3">Loading trace…</div>;
  return (
    <div className="px-4 py-3 bg-gray-800/40 border-t border-gray-700/50 space-y-3">
      <div className="grid grid-cols-2 md:grid-cols-4 gap-2 text-[10px]">
        {[["model", ix.model], ["tokens", ix.total_tokens], ["latency", ix.latency_ms != null ? `${ix.latency_ms.toFixed(0)}ms` : null], ["status", ix.status]].map(([k, v]) => (
          <div key={k as string} className="bg-gray-900 border border-gray-700 rounded px-2 py-1.5">
            <div className="text-gray-500">{k}</div>
            <div className={`font-mono ${k === "status" && v === "error" ? "text-red-400" : "text-gray-200"}`}>{v ?? "—"}</div>
          </div>
        ))}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-2">
        <div>
          <p className="text-[10px] text-gray-500 uppercase tracking-wide mb-1">Prompt</p>
          <pre className="text-[10px] text-gray-300 bg-gray-900 rounded p-2 max-h-32 overflow-auto font-mono whitespace-pre-wrap break-all">{ix.prompt ?? "—"}</pre>
        </div>
        <div>
          <p className="text-[10px] text-gray-500 uppercase tracking-wide mb-1">Completion</p>
          <pre className="text-[10px] text-gray-300 bg-gray-900 rounded p-2 max-h-32 overflow-auto font-mono whitespace-pre-wrap break-all">{ix.completion ?? "—"}</pre>
        </div>
      </div>

      <div>
        <p className="text-[10px] text-gray-500 uppercase tracking-wide mb-1.5">Trace Inspector</p>
        <Waterfall spans={ix.spans} />
      </div>
    </div>
  );
}

// ── Main dashboard ───────────────────────────────────────────────────────────--
export function TelemetryDashboard({
  agentName: agentNameProp = "", source: sourceProp = "",
}: { agentName?: string; source?: AgentSource | "" } = {}) {
  const [view, setView]           = useState<View>("feed");
  const [source, setSource]       = useState<AgentSource | "">(sourceProp);
  const [agentName, setAgentName] = useState(agentNameProp);
  const [securityAdmin, setSecurityAdmin] = useState(false);
  const [reveal, setReveal]       = useState(false);

  // When embedded in Investigate, the focused agent/source drives the filter.
  const scoped = !!agentNameProp;
  useEffect(() => {
    setSource(sourceProp);
    setAgentName(agentNameProp);
  }, [sourceProp, agentNameProp]);

  const [agents, setAgents]             = useState<TelemetryAgent[]>([]);
  const [interactions, setInteractions] = useState<UnifiedInteraction[]>([]);
  const [matrix, setMatrix]             = useState<ToolMatrixRow[]>([]);
  const [loading, setLoading]           = useState(true);
  const [error, setError]               = useState<string | null>(null);
  const [openId, setOpenId]             = useState<string | null>(null);

  useEffect(() => { api.telemetryAgents().then((d) => setAgents(d.agents)).catch(() => {}); }, []);

  const effectiveReveal = securityAdmin && reveal;

  const load = useCallback(() => {
    setLoading(true); setError(null);
    const src = source || undefined;
    Promise.all([
      api.telemetryInteractions({ source: src, agent_name: agentName || undefined, reveal: effectiveReveal, limit: 200 }),
      api.toolMatrix(src),
    ])
      .then(([feed, m]) => { setInteractions(feed.interactions); setMatrix(m.tools); })
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false));
  }, [source, agentName, effectiveReveal]);

  useEffect(() => { load(); }, [load]);

  const agentOptions = useMemo(() => {
    const matching = agents.filter((a) => !source || a.source === source);
    // Collapse same-named agents (e.g. a Copilot Studio bot arriving via both the
    // m365 audit and the studio feeds) into one option with the combined count, so
    // the filter shows one agent. Selecting it filters interactions by agent_name,
    // which spans both feeds.
    const byName = new Map<string, number>();
    for (const a of matching) byName.set(a.agent_name, (byName.get(a.agent_name) ?? 0) + a.count);
    return [...byName.entries()]
      .map(([agent_name, count]) => ({ agent_name, count }))
      .sort((x, y) => y.count - x.count);
  }, [agents, source]);
  const groundingRows = useMemo(
    () => interactions.filter((i) => i.source === "m365" || i.accessed_resources.length > 0),
    [interactions],
  );

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between flex-wrap gap-2">
        <div className="flex items-center gap-2">
          <h1 className="text-lg font-semibold">AI Telemetry</h1>
          {scoped && (
            <span className="text-[10px] px-2 py-0.5 rounded-full bg-blue-950 border border-blue-800 text-blue-300 font-mono">
              scoped: {agentNameProp}
            </span>
          )}
        </div>
        <span className="text-xs text-gray-500">{interactions.length} interactions</span>
      </div>

      {/* Global filter bar */}
      <div className="bg-gray-900 border border-gray-700 rounded-lg px-4 py-2.5 flex flex-wrap items-center gap-3 text-xs">
        <span className="text-gray-500 uppercase tracking-wide text-[10px] font-semibold">Filter</span>
        <select
          value={source}
          onChange={(e) => { setSource(e.target.value as AgentSource | ""); setAgentName(""); }}
          className="bg-gray-800 border border-gray-700 rounded px-2 py-1 text-gray-200"
        >
          <option value="">All agent types</option>
          {(Object.keys(SOURCE_META) as AgentSource[]).map((s) => (
            <option key={s} value={s}>{SOURCE_META[s].label}</option>
          ))}
        </select>
        <select
          value={agentName}
          onChange={(e) => setAgentName(e.target.value)}
          className="bg-gray-800 border border-gray-700 rounded px-2 py-1 text-gray-200 max-w-[14rem]"
        >
          <option value="">All agents</option>
          {agentOptions.map((a) => (
            <option key={a.agent_name} value={a.agent_name}>{a.agent_name} ({a.count})</option>
          ))}
        </select>

        {/* Payload masking */}
        <div className="ml-auto flex items-center gap-3">
          <label className="flex items-center gap-1.5 text-gray-500" title="Simulates the Security_Admin role until auth is wired in">
            <input type="checkbox" checked={securityAdmin} onChange={(e) => { setSecurityAdmin(e.target.checked); if (!e.target.checked) setReveal(false); }} />
            Security_Admin
          </label>
          <button
            disabled={!securityAdmin}
            onClick={() => setReveal((r) => !r)}
            className={`px-2.5 py-1 rounded border font-mono text-[11px] transition-colors ${
              !securityAdmin ? "border-gray-800 text-gray-600 cursor-not-allowed"
              : effectiveReveal ? "border-red-700 bg-red-950 text-red-300"
              : "border-gray-700 bg-gray-800 text-gray-300 hover:bg-gray-700"
            }`}
            title={securityAdmin ? "Toggle payload masking" : "Requires Security_Admin role"}
          >
            {effectiveReveal ? "🔓 payloads revealed" : "🔒 payloads masked"}
          </button>
          <button onClick={load} className="text-blue-400 hover:underline">Refresh</button>
        </div>
      </div>

      {/* View switcher */}
      <div className="flex gap-1 text-xs">
        {([["feed", "Interactions"], ["matrix", "Tool Matrix"], ["grounding", "Grounding Audit"]] as [View, string][]).map(([v, label]) => (
          <button key={v} onClick={() => setView(v)}
            className={`px-3 py-1.5 rounded-md border transition-colors ${
              view === v ? "border-blue-600 bg-blue-950/40 text-blue-300" : "border-gray-700 text-gray-400 hover:text-gray-200"
            }`}>
            {label}{v === "grounding" && groundingRows.length > 0 ? ` (${groundingRows.length})` : ""}
          </button>
        ))}
      </div>

      {loading && <div className="text-gray-500 text-sm p-8 flex gap-2"><span className="animate-spin text-blue-400">⟳</span> Loading telemetry…</div>}
      {error && <div className="text-red-400 text-sm p-4 bg-red-950/20 border border-red-900 rounded-lg">{error}</div>}

      {!loading && !error && (
        <>
          {/* INTERACTIONS + Trace Inspector */}
          {view === "feed" && (
            interactions.length === 0 ? (
              <div className="text-gray-500 text-sm p-8 text-center">No interactions yet. Send OTLP traces to <code className="text-green-400">/telemetry/otlp/v1/traces</code> or enable an integration in Settings.</div>
            ) : (
              <div className="bg-gray-900 border border-gray-700 rounded-lg overflow-hidden">
                <div className="grid grid-cols-[5rem_1fr_7rem_7rem_6rem_5rem_4rem] gap-2 px-4 py-2 border-b border-gray-700 text-[10px] text-gray-500 uppercase tracking-wide font-semibold">
                  <span>Type</span><span>Agent / Operation</span><span>Time</span><span>Model</span><span>User</span><span>Latency</span><span>Status</span>
                </div>
                <div className="divide-y divide-gray-800 max-h-[600px] overflow-y-auto">
                  {interactions.map((ix) => {
                    const open = openId === ix.interaction_id;
                    return (
                      <div key={ix.interaction_id}>
                        <button onClick={() => setOpenId(open ? null : ix.interaction_id)}
                          className={`w-full grid grid-cols-[5rem_1fr_7rem_7rem_6rem_5rem_4rem] gap-2 px-4 py-2.5 text-xs text-left transition-colors ${open ? "bg-gray-800" : "hover:bg-gray-800/50"}`}>
                          <span className="flex items-center gap-1">
                            <SourceBadge source={ix.source} />
                            {ix.merged_sources && (
                              <span title={`Merged from ${ix.merged_sources.join(" + ")}`}
                                className="text-[8px] font-mono px-1 rounded bg-amber-900/40 text-amber-300 border border-amber-800/50">+audit</span>
                            )}
                          </span>
                          <span className="text-gray-300 font-mono truncate">{ix.agent_name}<span className="text-gray-600"> · {ix.operation ?? "—"}</span></span>
                          <span className="text-gray-500 font-mono truncate"><ClientTime date={ix.timestamp} /></span>
                          <span className="text-emerald-400 font-mono truncate">{ix.model ?? "—"}</span>
                          <span className="text-gray-400 font-mono truncate">{ix.user ?? "—"}</span>
                          <span className="text-gray-500 font-mono">{ix.latency_ms != null ? `${ix.latency_ms.toFixed(0)}ms` : "—"}</span>
                          <span className={ix.status === "error" ? "text-red-400" : "text-green-400"}>{ix.status === "error" ? "✗" : "✓"} {ix.tools.length > 0 ? `${ix.tools.length}🔧` : ""}</span>
                        </button>
                        {open && <InteractionDetail id={ix.interaction_id} reveal={effectiveReveal} />}
                      </div>
                    );
                  })}
                </div>
              </div>
            )
          )}

          {/* TOOL MATRIX */}
          {view === "matrix" && (
            matrix.length === 0 ? (
              <div className="text-gray-500 text-sm p-8 text-center">No tool / plugin invocations observed yet.</div>
            ) : (
              <div className="bg-gray-900 border border-gray-700 rounded-lg overflow-hidden">
                <div className="grid grid-cols-[1fr_10rem_5rem_5rem_6rem_6rem] gap-2 px-4 py-2 border-b border-gray-700 text-[10px] text-gray-500 uppercase tracking-wide font-semibold">
                  <span>Tool / Plugin</span><span>Server / API</span><span>Calls</span><span>Failures</span><span>Fail rate</span><span>Avg latency</span>
                </div>
                <div className="divide-y divide-gray-800">
                  {matrix.map((t) => (
                    <div key={t.tool} className="grid grid-cols-[1fr_10rem_5rem_5rem_6rem_6rem] gap-2 px-4 py-2.5 text-xs items-center">
                      <span className="text-yellow-300 font-mono truncate">{t.tool}</span>
                      <span className="text-cyan-400 font-mono truncate">{t.server ?? "—"}</span>
                      <span className="text-gray-300 font-mono">{t.calls}</span>
                      <span className={t.failures > 0 ? "text-red-400 font-mono" : "text-gray-600 font-mono"}>{t.failures}</span>
                      <span className={`font-mono ${t.failure_rate > 0.2 ? "text-red-400" : t.failure_rate > 0 ? "text-yellow-400" : "text-green-400"}`}>{(t.failure_rate * 100).toFixed(1)}%</span>
                      <span className={`font-mono ${(t.avg_latency_ms ?? 0) > 1000 ? "text-orange-400" : "text-gray-300"}`}>{t.avg_latency_ms != null ? `${t.avg_latency_ms}ms` : "—"}</span>
                    </div>
                  ))}
                </div>
              </div>
            )
          )}

          {/* GROUNDING AUDIT */}
          {view === "grounding" && (
            groundingRows.length === 0 ? (
              <div className="text-gray-500 text-sm p-8 text-center">No M365 Copilot grounding events. Enable the O365 Activity API in Settings.</div>
            ) : (
              <div className="bg-gray-900 border border-gray-700 rounded-lg overflow-hidden">
                <div className="grid grid-cols-[8rem_10rem_8rem_1fr] gap-2 px-4 py-2 border-b border-gray-700 text-[10px] text-gray-500 uppercase tracking-wide font-semibold">
                  <span>Time</span><span>User</span><span>Application</span><span>Accessed Resources</span>
                </div>
                <div className="divide-y divide-gray-800 max-h-[600px] overflow-y-auto">
                  {groundingRows.map((ix) => (
                    <div key={ix.interaction_id} className="grid grid-cols-[8rem_10rem_8rem_1fr] gap-2 px-4 py-2.5 text-xs">
                      <span className="text-gray-600 font-mono"><ClientTime date={ix.timestamp} /></span>
                      <span className="text-blue-400 font-mono truncate">{ix.user ?? "—"}</span>
                      <span className="text-gray-400 font-mono truncate">{ix.application ?? "—"}</span>
                      <div className="flex flex-wrap gap-1">
                        {ix.accessed_resources.length === 0 && <span className="text-gray-600">—</span>}
                        {ix.accessed_resources.map((r, i) => (
                          <span key={i}
                            className={`px-1.5 py-0.5 rounded border text-[10px] font-mono ${r.sensitivity_label ? "border-red-800 bg-red-950/40 text-red-300" : "border-gray-700 bg-gray-800 text-gray-300"}`}
                            title={`${r.type ?? "resource"}${r.url ? ` · ${r.url}` : ""}${r.sensitivity_label ? ` · ${r.sensitivity_label}` : ""}`}>
                            {r.type === "SharePoint" ? "📄" : r.type === "OneDrive" ? "📁" : r.type === "Email" ? "✉️" : "🔗"} {r.name ?? r.id}
                            {r.sensitivity_label ? " 🛡️" : ""}
                          </span>
                        ))}
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            )
          )}
        </>
      )}
    </div>
  );
}

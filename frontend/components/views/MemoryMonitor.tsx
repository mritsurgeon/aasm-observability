"use client";

// ── Memory monitor ────────────────────────────────────────────────────────────
// Estate-wide (or agent-scoped) memory state across the chain, memory events, and
// vector DB, with heuristic poisoning detection and a lexical drift proxy. See
// lib/memoryRisk.ts for what's a real signal vs. a labelled approximation.

import { useMemo, useState } from "react";
import { useMemoryRows } from "@/hooks/useMemoryRows";
import { analyzeMemory, type MemRow, type PoisonFlag } from "@/lib/memoryRisk";
import { EmptyState } from "@/components/shared";
import { useNavigation } from "@/lib/navigation";

function riskColor(r: number) {
  return r >= 0.6 ? "text-red-400" : r >= 0.3 ? "text-yellow-400" : "text-green-400";
}
function riskBar(r: number) {
  return r >= 0.6 ? "#ef4444" : r >= 0.3 ? "#eab308" : "#22c55e";
}
const SEV_CLS: Record<PoisonFlag["severity"], string> = {
  high:   "bg-red-950 border-red-700 text-red-300",
  medium: "bg-amber-950 border-amber-700 text-amber-300",
  low:    "bg-gray-800 border-gray-600 text-gray-400",
};
const SOURCE_BADGE: Record<MemRow["source"], string> = {
  chain:    "bg-purple-950 border-purple-800 text-purple-400",
  event:    "bg-blue-950 border-blue-800 text-blue-400",
  vectordb: "bg-cyan-950 border-cyan-800 text-cyan-400",
};

export function MemoryMonitor({ agentId, compact = false }: { agentId?: string; compact?: boolean }) {
  const { rows, loading, error, reload } = useMemoryRows(agentId);
  const analysis = useMemo(() => analyzeMemory(rows), [rows]);
  const [openAgent, setOpenAgent] = useState<string | null>(null);

  if (loading) return (
    <div className="text-gray-500 text-sm p-8 flex gap-2">
      <span className="animate-spin text-blue-400">⟳</span> Analysing memory…
    </div>
  );
  if (error) return (
    <div className="text-red-400 text-sm p-4">
      {error}<button onClick={reload} className="ml-3 text-blue-400 hover:underline text-xs">Retry</button>
    </div>
  );
  if (rows.length === 0) {
    // In a scoped (Investigate) context, an agent simply having no memory writes
    // is normal — don't show the global "connect an agent" onboarding.
    return agentId
      ? <div className="text-gray-500 text-sm p-6 italic">No memory writes recorded for this agent.</div>
      : <EmptyState />;
  }

  return (
    <div className="space-y-4">
      {/* Summary stats */}
      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3 text-center">
        <Stat label="Memory writes" value={analysis.totalWrites} />
        <Stat label="Agents" value={analysis.agents.length} />
        <Stat label="Vector ops" value={analysis.agents.reduce((s, a) => s + a.vectorOps, 0)} />
        <Stat label="Flagged writes" value={analysis.totalFlagged} danger={analysis.totalFlagged > 0} />
      </div>

      {/* Honesty note about drift */}
      <p className="text-[10px] text-gray-600 italic">
        Poisoning flags are heuristic pattern matches. &ldquo;Drift&rdquo; is a lexical proxy
        (token-overlap between consecutive writes) — not an embedding/vector-space score.
      </p>

      {/* Per-agent memory health */}
      <div className="space-y-2">
        <h3 className="text-xs font-semibold uppercase tracking-wide text-gray-500">Memory health by agent</h3>
        {analysis.agents.map((a) => {
          const isOpen = openAgent === a.agent_id;
          const agentRows = rows.filter((r) => r.agent_id === a.agent_id);
          return (
            <div key={a.agent_id} className="border border-gray-700 rounded-lg bg-gray-900 overflow-hidden">
              <button
                onClick={() => setOpenAgent(isOpen ? null : a.agent_id)}
                className="w-full px-4 py-2.5 flex items-center gap-3 text-xs text-left hover:bg-gray-800/50 transition-colors"
              >
                <span className={`font-bold font-mono w-10 ${riskColor(a.risk)}`}>{(a.risk * 100).toFixed(0)}%</span>
                <span className="text-gray-200 font-mono flex-1 truncate">{a.agent_id}</span>
                <span className="text-gray-500">{a.writes} writes</span>
                {a.vectorOps > 0 && <span className="text-cyan-400">{a.vectorOps} vec</span>}
                {a.flaggedRows > 0 && <span className="text-red-400">{a.flaggedRows} flagged</span>}
                <span className="text-gray-600 hidden sm:inline">drift {(a.drift * 100).toFixed(0)}%</span>
                <span className="text-gray-600">{isOpen ? "▲" : "▼"}</span>
              </button>

              {isOpen && (
                <div className="border-t border-gray-700 px-4 py-3 space-y-3">
                  {/* risk bar */}
                  <div className="h-1.5 rounded-full bg-gray-700 overflow-hidden">
                    <div className="h-full rounded-full" style={{ width: `${a.risk * 100}%`, background: riskBar(a.risk) }} />
                  </div>
                  {a.topFlags.length > 0 && (
                    <div className="flex flex-wrap gap-1">
                      {a.topFlags.map((f) => (
                        <span key={f} className="px-1.5 py-0.5 rounded border text-[9px] font-mono bg-red-950 border-red-800 text-red-300">{f}</span>
                      ))}
                    </div>
                  )}
                  {/* recent writes for this agent */}
                  <div className="space-y-1.5">
                    {agentRows.slice(0, compact ? 5 : 20).map((r) => <WriteRow key={r.id} row={r} />)}
                  </div>
                </div>
              )}
            </div>
          );
        })}
      </div>

      {/* Flagged writes (poisoning hot-list) — with the "why" */}
      {analysis.flaggedRows.length > 0 && (
        <div className="space-y-2">
          <h3 className="text-xs font-semibold uppercase tracking-wide text-red-400">
            ⚠ Suspected poisoning ({analysis.flaggedRows.length})
          </h3>
          <div className="space-y-2">
            {analysis.flaggedRows.slice(0, compact ? 5 : 50).map((entry) => (
              <FlaggedWrite key={entry.row.id} entry={entry} />
            ))}
          </div>
        </div>
      )}
    </div>
  );
}

// ── Compact dashboard summary ─────────────────────────────────────────────────
// Lives in a Command Center panel; deep-links to the full Memory monitor.
export function MemoryHealthSummary() {
  const { rows, loading } = useMemoryRows();
  const { setView } = useNavigation();
  const analysis = useMemo(() => analyzeMemory(rows), [rows]);

  if (loading) return <div className="text-gray-500 text-sm p-6">Analysing memory…</div>;
  if (rows.length === 0) return <div className="text-gray-500 text-sm p-6 italic">No memory writes yet.</div>;

  const atRisk = analysis.agents.filter((a) => a.risk >= 0.3);

  return (
    <div className="p-3 space-y-3">
      <div className="grid grid-cols-3 gap-2 text-center">
        <Stat label="Writes" value={analysis.totalWrites} />
        <Stat label="Vector ops" value={analysis.agents.reduce((s, a) => s + a.vectorOps, 0)} />
        <Stat label="Flagged" value={analysis.totalFlagged} danger={analysis.totalFlagged > 0} />
      </div>
      {atRisk.length > 0 ? (
        <div className="space-y-1">
          <p className="text-[10px] uppercase tracking-wide text-gray-500">At-risk agents</p>
          {atRisk.slice(0, 4).map((a) => (
            <div key={a.agent_id} className="flex items-center gap-2 text-xs">
              <span className={`font-mono font-bold w-9 ${riskColor(a.risk)}`}>{(a.risk * 100).toFixed(0)}%</span>
              <span className="text-gray-300 font-mono flex-1 truncate">{a.agent_id}</span>
              {a.topFlags[0] && (
                <span className="px-1.5 py-0.5 rounded border text-[9px] font-mono bg-red-950 border-red-800 text-red-300">{a.topFlags[0]}</span>
              )}
            </div>
          ))}
        </div>
      ) : (
        <p className="text-xs text-green-400">No poisoning indicators detected.</p>
      )}
      <button onClick={() => setView("memory")} className="text-xs text-blue-400 hover:underline">
        Open Memory monitor →
      </button>
    </div>
  );
}

function Stat({ label, value, danger = false }: { label: string; value: number; danger?: boolean }) {
  return (
    <div className={`rounded-lg border px-3 py-2 ${danger ? "bg-red-950/30 border-red-800" : "bg-gray-900 border-gray-700"}`}>
      <div className={`text-lg font-bold font-mono ${danger ? "text-red-400" : "text-gray-200"}`}>{value}</div>
      <div className="text-[10px] text-gray-500">{label}</div>
    </div>
  );
}

// A flagged write with full explainability: per-flag reason + matched evidence,
// and an expander for the complete payload (so the "why" is never truncated away).
function FlaggedWrite({ entry }: { entry: { row: MemRow; flags: PoisonFlag[]; score: number } }) {
  const { row, flags, score } = entry;
  const [expanded, setExpanded] = useState(false);
  return (
    <div className="border border-red-900/60 bg-red-950/20 rounded-lg px-3 py-2 text-xs">
      <div className="flex items-center gap-2 mb-2">
        <span className={`font-bold font-mono ${riskColor(score)}`}>{(score * 100).toFixed(0)}%</span>
        <span className="text-gray-200 font-mono truncate">{row.agent_id}</span>
        <span className={`px-1.5 py-0.5 rounded border text-[9px] font-mono ${SOURCE_BADGE[row.source]}`}>{row.source}</span>
        <span className="text-purple-400 font-mono text-[10px] truncate">{row.key}</span>
        <span className="ml-auto text-gray-600 font-mono text-[10px] flex-shrink-0">{new Date(row.timestamp).toLocaleString()}</span>
      </div>

      {/* Per-flag explanation: what triggered, why it matters, and the matched text */}
      <div className="space-y-1.5 mb-2">
        {flags.map((f, i) => (
          <div key={i} className="rounded border border-white/10 bg-black/30 px-2 py-1.5">
            <div className="flex items-center gap-2 mb-1">
              <span className={`px-1.5 py-0.5 rounded border text-[9px] font-mono ${SEV_CLS[f.severity]}`}>{f.label}</span>
              <span className="text-[9px] text-gray-500 uppercase tracking-wide">{f.severity}</span>
            </div>
            <p className="text-[10px] text-gray-400 leading-relaxed">{f.why}</p>
            <p className="text-[10px] mt-1">
              <span className="text-gray-600">matched: </span>
              <span className="text-amber-300 font-mono break-all">&ldquo;{f.evidence}&rdquo;</span>
            </p>
          </div>
        ))}
      </div>

      {/* Full payload */}
      <button onClick={() => setExpanded(!expanded)} className="text-[10px] text-blue-400 hover:underline">
        {expanded ? "hide full write" : "show full write"}
      </button>
      {expanded ? (
        <pre className="mt-1 text-[10px] text-gray-300 bg-gray-900 rounded p-2 overflow-auto max-h-72 font-mono whitespace-pre-wrap break-all">{row.payload}</pre>
      ) : (
        <p className="mt-1 text-[10px] text-gray-500 font-mono break-all">
          {row.payload.slice(0, 160)}{row.payload.length > 160 ? "…" : ""}
        </p>
      )}
    </div>
  );
}

function WriteRow({ row }: { row: MemRow }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="bg-gray-950/60 border border-gray-800 rounded">
      <button onClick={() => setOpen(!open)} className="w-full px-2.5 py-1.5 flex items-center gap-2 text-[11px] text-left hover:bg-gray-800/40">
        <span className="text-gray-600 font-mono">{new Date(row.timestamp).toLocaleTimeString()}</span>
        <span className="text-purple-400 font-mono">{row.key}</span>
        <span className="text-gray-400 font-mono flex-1 truncate">{row.payload.slice(0, 70)}</span>
        <span className={`px-1 py-0.5 rounded border text-[8px] font-mono ${SOURCE_BADGE[row.source]}`}>{row.source}</span>
      </button>
      {open && (
        <pre className="text-[10px] text-gray-400 bg-gray-900 rounded m-1 p-2 overflow-auto max-h-40 font-mono whitespace-pre-wrap break-all">
          {row.payload}
        </pre>
      )}
    </div>
  );
}

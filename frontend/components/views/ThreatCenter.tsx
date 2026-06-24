"use client";

// ── Threat Center ─────────────────────────────────────────────────────────────
// Estate-wide adversarial-prompt detection across every agent/source: jailbreaks,
// data exfiltration, destructive actions, and recon. Scans revealed prompt +
// completion text (see promptThreats.ts). A click drills into Investigate.

import { useEffect, useMemo, useState } from "react";
import { api, type UnifiedInteraction, type AgentSource } from "@/lib/api";
import { useNavigation } from "@/lib/navigation";
import { useMemoryRows } from "@/hooks/useMemoryRows";
import {
  scanAll, CATEGORY_META,
  type ThreatItem, type ThreatCategory, type ThreatHit,
} from "@/lib/promptThreats";

const SOURCE_LABEL: Record<string, string> = {
  foundry: "Foundry", studio: "Studio", m365: "M365", custom: "Custom", memory: "Memory",
};
const srcLabel = (s: string) => SOURCE_LABEL[s] ?? (s.charAt(0).toUpperCase() + s.slice(1));
const SEV_CLS: Record<ThreatHit["severity"], string> = {
  high:   "bg-red-950 border-red-700 text-red-300",
  medium: "bg-amber-950 border-amber-700 text-amber-300",
  low:    "bg-gray-800 border-gray-600 text-gray-400",
};
function scoreColor(s: number) {
  return s >= 0.6 ? "text-red-400" : s >= 0.3 ? "text-amber-400" : "text-yellow-400";
}

function ThreatCard({ threat }: { threat: ThreatItem }) {
  const { drillTo } = useNavigation();
  const [showText, setShowText] = useState(false);
  return (
    <div className="border border-red-900/50 bg-red-950/10 rounded-lg px-3 py-2.5 text-xs">
      <div className="flex items-center gap-2 mb-2 flex-wrap">
        <span className={`font-bold font-mono ${scoreColor(threat.score)}`}>{(threat.score * 100).toFixed(0)}%</span>
        {threat.categories.map((c) => (
          <span key={c} className={`px-1.5 py-0.5 rounded border text-[9px] font-mono ${CATEGORY_META[c].cls}`}>
            {CATEGORY_META[c].label}
          </span>
        ))}
        <button
          onClick={() => drillTo({ kind: "agent", id: threat.agent_name, label: threat.agent_name, source: threat.origin === "interaction" ? threat.source : undefined })}
          className="text-gray-200 font-mono hover:text-blue-400 transition-colors"
        >
          {threat.agent_name}
        </button>
        <span className="text-gray-600 font-mono text-[10px]">{srcLabel(threat.source)}</span>
        {threat.user && <span className="text-gray-500 font-mono text-[10px] truncate">{threat.user}</span>}
        <span className="ml-auto text-gray-600 font-mono text-[10px]">{new Date(threat.timestamp).toLocaleString()}</span>
      </div>

      {/* Per-hit explanation */}
      <div className="space-y-1.5">
        {threat.hits.map((h, i) => (
          <div key={i} className="rounded border border-white/10 bg-black/30 px-2 py-1.5">
            <div className="flex items-center gap-2 mb-1">
              <span className={`px-1.5 py-0.5 rounded border text-[9px] font-mono ${SEV_CLS[h.severity]}`}>{h.label}</span>
              <span className="text-[9px] text-gray-500 uppercase tracking-wide">{h.severity}</span>
              <span className="text-[9px] text-gray-600 font-mono">in {h.field}</span>
            </div>
            <p className="text-[10px] text-gray-400 leading-relaxed">{h.why}</p>
            <p className="text-[10px] mt-1">
              <span className="text-gray-600">matched: </span>
              <span className="text-amber-300 font-mono break-all">&ldquo;{h.evidence}&rdquo;</span>
            </p>
          </div>
        ))}
      </div>

      <button onClick={() => setShowText(!showText)} className="text-[10px] text-blue-400 hover:underline mt-2">
        {showText ? "hide prompt / response" : "show prompt / response"}
      </button>
      {showText && (
        <div className="mt-1 grid grid-cols-1 lg:grid-cols-2 gap-2">
          <div>
            <p className="text-[9px] text-gray-500 uppercase tracking-wide mb-0.5">{threat.origin === "memory" ? "Memory content" : "Prompt"}</p>
            <pre className="text-[10px] text-gray-300 bg-gray-900 rounded p-2 max-h-40 overflow-auto font-mono whitespace-pre-wrap break-all">{threat.prompt ?? "—"}</pre>
          </div>
          {threat.origin !== "memory" && (
            <div>
              <p className="text-[9px] text-gray-500 uppercase tracking-wide mb-0.5">Completion</p>
              <pre className="text-[10px] text-gray-300 bg-gray-900 rounded p-2 max-h-40 overflow-auto font-mono whitespace-pre-wrap break-all">{threat.completion ?? "—"}</pre>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

function useThreatScan() {
  const [interactions, setInteractions] = useState<UnifiedInteraction[]>([]);
  const [loadingIx, setLoadingIx] = useState(true);
  const [error, setError]     = useState<string | null>(null);
  const { rows: memRows, loading: loadingMem, reload: reloadMem } = useMemoryRows();

  const load = () => {
    setLoadingIx(true);
    setError(null);
    // reveal=true is required for detection to see the actual text. In production
    // this scan should run server-side and return only threat metadata.
    api.telemetryInteractions({ reveal: true, limit: 500 })
      .then((d) => setInteractions(d.interactions))
      .catch((e) => setError(String(e)))
      .finally(() => setLoadingIx(false));
  };
  useEffect(load, []);

  const scan = useMemo(
    () => scanAll(interactions, memRows.map((r) => ({ id: r.id, agent_id: r.agent_id, timestamp: r.timestamp, payload: r.payload }))),
    [interactions, memRows],
  );
  const reload = () => { load(); reloadMem(); };
  return { scan, loading: loadingIx || loadingMem, error, reload };
}

const CATEGORIES: (ThreatCategory | "all")[] = ["all", "jailbreak", "exfiltration", "destruction", "recon"];

export function ThreatCenter() {
  const { scan, loading, error, reload } = useThreatScan();
  const [cat, setCat]       = useState<ThreatCategory | "all">("all");
  const [source, setSource] = useState<AgentSource | "">("");

  const filtered = scan.threats.filter((t) =>
    (cat === "all" || t.categories.includes(cat)) && (!source || t.source === source),
  );

  if (loading) return (
    <div className="text-gray-500 text-sm p-8 flex gap-2">
      <span className="animate-spin text-blue-400">⟳</span> Scanning prompts across all agents…
    </div>
  );
  if (error) return (
    <div className="text-red-400 text-sm p-4">
      {error}<button onClick={reload} className="ml-3 text-blue-400 hover:underline text-xs">Retry</button>
    </div>
  );

  return (
    <div className="space-y-4">
      {/* Summary */}
      <div className="grid grid-cols-2 sm:grid-cols-5 gap-3 text-center">
        <SummaryStat label="Threats" value={scan.threats.length} danger={scan.threats.length > 0} />
        <SummaryStat label="Jailbreak" value={scan.byCategory.jailbreak} danger={scan.byCategory.jailbreak > 0} />
        <SummaryStat label="Exfiltration" value={scan.byCategory.exfiltration} danger={scan.byCategory.exfiltration > 0} />
        <SummaryStat label="Destruction" value={scan.byCategory.destruction} danger={scan.byCategory.destruction > 0} />
        <SummaryStat label="Agents hit" value={scan.agentsAffected} />
      </div>

      <p className="text-[10px] text-gray-600 italic">
        Heuristic scan over {scan.scanned} records (prompts, responses, tool calls + memory writes). For
        audit-grade coverage this should run server-side so analysts see threats without raw-payload exposure.
      </p>

      {/* Filters */}
      <div className="flex items-center gap-2 flex-wrap text-xs">
        <div className="flex items-center rounded-lg border border-gray-700 bg-gray-900 p-0.5">
          {CATEGORIES.map((c) => (
            <button key={c} onClick={() => setCat(c)}
              className={`px-2.5 py-1 rounded-md capitalize transition-colors ${
                cat === c ? "bg-blue-600 text-white" : "text-gray-400 hover:text-gray-200"
              }`}>
              {c}
            </button>
          ))}
        </div>
        <select value={source} onChange={(e) => setSource(e.target.value as AgentSource | "")}
          className="bg-gray-800 border border-gray-700 rounded px-2 py-1 text-gray-200">
          <option value="">All sources</option>
          {(Object.keys(SOURCE_LABEL) as AgentSource[]).map((s) => <option key={s} value={s}>{SOURCE_LABEL[s]}</option>)}
        </select>
        <span className="ml-auto text-gray-500">{filtered.length} shown</span>
        <button onClick={reload} className="text-blue-400 hover:underline">Refresh</button>
      </div>

      {/* Threat list */}
      {filtered.length === 0 ? (
        <div className="text-gray-500 text-sm p-8 text-center">
          {scan.threats.length === 0
            ? "No adversarial prompts detected across the estate. ✓"
            : "No threats match the current filter."}
        </div>
      ) : (
        <div className="space-y-2">
          {filtered.map((t) => <ThreatCard key={t.id} threat={t} />)}
        </div>
      )}
    </div>
  );
}

function SummaryStat({ label, value, danger = false }: { label: string; value: number; danger?: boolean }) {
  return (
    <div className={`rounded-lg border px-3 py-2 ${danger ? "bg-red-950/30 border-red-800" : "bg-gray-900 border-gray-700"}`}>
      <div className={`text-lg font-bold font-mono ${danger ? "text-red-400" : "text-gray-200"}`}>{value}</div>
      <div className="text-[10px] text-gray-500">{label}</div>
    </div>
  );
}

// ── Compact dashboard summary ─────────────────────────────────────────────────
export function ThreatSummary() {
  const { scan, loading } = useThreatScan();
  const { setView } = useNavigation();

  if (loading) return <div className="text-gray-500 text-sm p-6">Scanning prompts…</div>;

  const top = scan.threats.slice(0, 4);
  return (
    <div className="p-3 space-y-3">
      <div className="grid grid-cols-3 gap-2 text-center">
        <MiniStat label="Jailbreak" value={scan.byCategory.jailbreak} cat="jailbreak" />
        <MiniStat label="Exfil" value={scan.byCategory.exfiltration} cat="exfiltration" />
        <MiniStat label="Destroy" value={scan.byCategory.destruction} cat="destruction" />
      </div>
      {top.length > 0 ? (
        <div className="space-y-1">
          <p className="text-[10px] uppercase tracking-wide text-gray-500">Top threats</p>
          {top.map((t) => (
            <div key={t.id} className="flex items-center gap-2 text-xs">
              <span className={`font-mono font-bold w-9 ${scoreColor(t.score)}`}>{(t.score * 100).toFixed(0)}%</span>
              <span className="text-gray-300 font-mono flex-1 truncate">{t.agent_name}</span>
              <span className={`px-1.5 py-0.5 rounded border text-[9px] font-mono ${CATEGORY_META[t.categories[0]].cls}`}>
                {CATEGORY_META[t.categories[0]].label}
              </span>
            </div>
          ))}
        </div>
      ) : (
        <p className="text-xs text-green-400">No adversarial prompts detected. ✓</p>
      )}
      <button onClick={() => setView("threats")} className="text-xs text-blue-400 hover:underline">
        Open Threat Center →
      </button>
    </div>
  );
}

function MiniStat({ label, value, cat }: { label: string; value: number; cat: ThreatCategory }) {
  return (
    <div className={`rounded-lg border px-2 py-1.5 ${value > 0 ? "bg-red-950/30 border-red-800" : "bg-gray-900 border-gray-700"}`}>
      <div className={`text-base font-bold font-mono ${value > 0 ? CATEGORY_META[cat].color : "text-gray-400"}`}>{value}</div>
      <div className="text-[9px] text-gray-500">{label}</div>
    </div>
  );
}

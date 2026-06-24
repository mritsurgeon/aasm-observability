"use client";

// ── Risk view ─────────────────────────────────────────────────────────────────
// The threat-hunt entry point. In the new IA this is the centrepiece of Command
// Center: a ranked list of risky sessions where a click drills into Investigate.
// The factor metadata + verdict helper are reused by Investigate's verdict banner.

import { useCallback, useEffect, useState } from "react";
import { api, type RiskSession } from "@/lib/api";
import { EmptyState } from "@/components/shared";
import { useNavigation } from "@/lib/navigation";

export const RISK_FACTOR_META: Array<{
  match: RegExp;
  icon: string;
  color: string;
  weight: number;
  description: string;
}> = [
  {
    match: /external contact/i, icon: "🌐", color: "text-orange-400", weight: 0.36,
    description: "The agent made outbound API or network calls. This is the highest-weight signal — it can indicate data exfiltration, C2 communication, or an agent reaching outside its expected scope. Review which endpoints were contacted and whether they were authorised.",
  },
  {
    match: /error rate/i, icon: "⚠️", color: "text-red-400", weight: 0.30,
    description: "A significant share of events resulted in errors. Elevated error rates can point to injection probing (deliberately malformed inputs), broken tool chains, or an agent operating outside its training distribution. Check the metadata.error fields for patterns.",
  },
  {
    match: /high event volume/i, icon: "📊", color: "text-yellow-400", weight: 0.15,
    description: "More than 30 events fired in a single session. High volume may indicate a runaway loop, automated scraping, or an agent that was not given adequate stop conditions. Compare against typical session sizes for this agent.",
  },
  {
    match: /namespace/i, icon: "🔄", color: "text-cyan-400", weight: 0.10,
    description: "Tools from more than 3 distinct namespaces were invoked. Broad tool access increases the blast radius of a compromised or misbehaving agent. An agent that only needs file I/O should not be touching network or system namespaces.",
  },
  {
    match: /llm/i, icon: "🤖", color: "text-blue-400", weight: 0.08,
    description: "One or more LLM inference calls were made. LLM usage adds risk via prompt injection (malicious content in retrieved context hijacking the model's instructions) and potential leakage of sensitive data included in prompts.",
  },
  {
    match: /memory/i, icon: "💾", color: "text-purple-400", weight: 0.05,
    description: "The agent wrote to persistent memory or a vector store. Memory writes can be used to persist poisoned context across sessions, store exfiltrated data, or influence future agent reasoning in unintended ways.",
  },
  {
    match: /off.hours/i, icon: "🌙", color: "text-indigo-400", weight: 0.05,
    description: "Activity occurred outside normal business hours (06:00–22:00 UTC). Legitimate scheduled agents are expected; unplanned off-hours activity from interactive agents warrants manual review.",
  },
];

export function parseFactor(text: string) {
  return RISK_FACTOR_META.find((m) => m.match.test(text))
    ?? { icon: "•", color: "text-gray-400", weight: 0, description: "" };
}

export function RiskScoreBar({ score }: { score: number }) {
  const pct   = Math.min(score * 100, 100);
  const color = score >= 0.75 ? "#ef4444" : score >= 0.45 ? "#eab308" : "#22c55e";
  return (
    <div className="w-full h-1.5 rounded-full bg-gray-700 overflow-hidden">
      <div
        className="h-full rounded-full transition-all duration-500"
        style={{ width: `${pct}%`, background: color }}
      />
    </div>
  );
}

/** Plain-English risk narrative — used by Investigate's verdict banner. */
export function riskVerdict(s: RiskSession): string {
  const level =
    s.insight === "critical_risk" ? "Critical" : s.insight === "elevated_risk" ? "Elevated" : "Normal";
  if (s.reasoning.length === 0) {
    return `${level}: no notable risk factors detected across ${s.event_count} events.`;
  }
  // Strip the trailing "(+0.xx)" weight annotation for readability.
  const factors = s.reasoning.map((r) => r.replace(/\s*\([+-][\d.]+\)\s*$/, "").trim());
  const joined =
    factors.length === 1
      ? factors[0]
      : `${factors.slice(0, -1).join(", ")} and ${factors[factors.length - 1]}`;
  return `${level}: ${joined}.`;
}

export function insightLabel(i: string) {
  return i === "critical_risk"
    ? <span className="px-2 py-0.5 rounded border text-[10px] font-mono uppercase tracking-wide bg-red-950 border-red-700 text-red-400">Critical</span>
    : i === "elevated_risk"
    ? <span className="px-2 py-0.5 rounded border text-[10px] font-mono uppercase tracking-wide bg-yellow-950 border-yellow-700 text-yellow-400">Elevated</span>
    : <span className="px-2 py-0.5 rounded border text-[10px] font-mono uppercase tracking-wide bg-green-950 border-green-800 text-green-400">Normal</span>;
}

export function insightBg(i: string) {
  return i === "critical_risk" ? "bg-red-950 border-red-800"
    : i === "elevated_risk" ? "bg-yellow-950 border-yellow-800"
    : "bg-gray-900 border-gray-700";
}

/**
 * Ranked risky-session list. A row click drills into Investigate, focused on the
 * session, with that session's events pre-highlighted in the sequence lane.
 */
export function RiskView({ limit = 20 }: { limit?: number }) {
  const { drillTo } = useNavigation();
  const [data, setData]       = useState<{ sessions: RiskSession[]; summary: Record<string, number> } | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError]     = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    api.riskSessions(limit)
      .then(setData)
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false));
  }, [limit]);

  useEffect(() => { load(); }, [load]);

  if (loading) return (
    <div className="text-gray-500 text-sm p-8 flex gap-2">
      <span className="animate-spin text-blue-400">⟳</span> Loading risk data…
    </div>
  );

  if (error) return (
    <div className="text-red-400 text-sm p-4 bg-red-950/20 border border-red-900 rounded-lg">
      {error}
      <button onClick={load} className="ml-3 text-blue-400 hover:underline text-xs">Retry</button>
    </div>
  );

  if (!data || data.sessions.length === 0) return <EmptyState />;

  return (
    <div className="space-y-3">
      {/* Summary pills */}
      <div className="flex items-center gap-3 text-xs">
        {data.summary.critical > 0 && (
          <span className="px-3 py-1 rounded-full bg-red-950 border border-red-800 text-red-400 font-semibold">
            🔴 {data.summary.critical} critical
          </span>
        )}
        {data.summary.elevated > 0 && (
          <span className="px-3 py-1 rounded-full bg-yellow-950 border border-yellow-800 text-yellow-400 font-semibold">
            🟡 {data.summary.elevated} elevated
          </span>
        )}
        <span className="px-3 py-1 rounded-full bg-gray-800 border border-gray-700 text-green-400 font-semibold">
          🟢 {data.summary.normal} normal
        </span>
        <span className="ml-auto text-gray-500">{data.summary.total} sessions analysed</span>
        <button onClick={load} className="text-blue-400 hover:underline">Refresh</button>
      </div>

      {/* Ranked sessions — click to investigate */}
      <div className="space-y-2">
        {data.sessions.map((s) => (
          <button
            key={s.session_id}
            onClick={() => drillTo({ kind: "session", id: s.session_id, label: s.agent_id })}
            className={`w-full border rounded-lg px-4 py-3 flex items-center gap-3 text-xs text-left hover:bg-white/5 transition-colors ${insightBg(s.insight)}`}
          >
            <span className="font-bold text-sm w-12 flex-shrink-0 font-mono text-white">
              {(s.risk_score * 100).toFixed(0)}%
            </span>
            {insightLabel(s.insight)}
            <span className="text-gray-300 font-mono truncate">{s.agent_id}</span>
            <span className="text-gray-600 font-mono ml-auto hidden sm:block">{s.session_id.slice(0, 16)}…</span>
            <span className="text-gray-500 flex-shrink-0">{s.event_count} evts</span>
            <span className="text-blue-400 flex-shrink-0">Investigate →</span>
          </button>
        ))}
      </div>
    </div>
  );
}

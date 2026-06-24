"use client";

// ── Investigate (meso zoom) ───────────────────────────────────────────────────
// One focused entity in view: plain-English risk verdict, a sequence lane with
// suspicious events flagged, and sub-views for reconstructed reasoning, memory
// writes, and the agent's tool pivot. Driven entirely by the navigation focus.

import { useEffect, useMemo, useState } from "react";
import { api, type AgentSource, type RiskSession, type TimelineEvent, type TimelineSession } from "@/lib/api";
import { useNavigation } from "@/lib/navigation";
import { TYPE_COLORS } from "@/components/shared";
import {
  RiskScoreBar, parseFactor, riskVerdict, insightLabel, insightBg,
} from "@/components/views/RiskView";
import { MemoryMonitor } from "@/components/views/MemoryMonitor";
import { ToolsView } from "@/components/views/ToolsView";
import { ChainOfThought } from "@/components/views/ChainOfThought";
import { TelemetryDashboard } from "@/components/TelemetryDashboard";

type SubView = "sequence" | "reasoning" | "telemetry" | "memory" | "tools";

const SUB_VIEWS: { id: SubView; label: string }[] = [
  { id: "sequence",  label: "Sequence" },
  { id: "reasoning", label: "Chain-of-Thought" },
  { id: "telemetry", label: "Telemetry" },
  { id: "memory",    label: "Memory" },
  { id: "tools",     label: "Tools" },
];

// ── Sequence lane ─────────────────────────────────────────────────────────────
function SequenceLane({ events }: { events: TimelineEvent[] }) {
  const { isHighlighted } = useNavigation();
  const ordered = useMemo(
    () => [...events].sort((a, b) => new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime()),
    [events],
  );
  if (ordered.length === 0)
    return <div className="text-gray-500 text-sm p-8 italic">No events in this session.</div>;

  return (
    <div className="space-y-1.5">
      {ordered.map((ev) => {
        const flagged  = isHighlighted(ev.id);
        const hasError = !!ev.metadata?.error;
        return (
          <div
            key={ev.id}
            className={`flex items-center gap-3 rounded-lg border px-3 py-2 text-xs ${
              flagged ? "border-red-700 bg-red-950/30" : "border-gray-700 bg-gray-900"
            }`}
          >
            <span className={`font-mono font-semibold w-20 flex-shrink-0 ${TYPE_COLORS[ev.type] ?? "text-gray-400"}`}>
              {ev.type}
            </span>
            <span className="text-gray-200 font-mono flex-1 truncate">{ev.name}</span>
            {hasError && <span className="text-red-500 text-[10px]">ERR</span>}
            {flagged && (
              <span className="px-1.5 py-0.5 rounded border text-[9px] font-mono bg-red-950 border-red-700 text-red-300">flagged</span>
            )}
            <span className="text-gray-600 font-mono flex-shrink-0">{new Date(ev.timestamp).toLocaleTimeString()}</span>
          </div>
        );
      })}
    </div>
  );
}

// ── Empty-state hint ──────────────────────────────────────────────────────────
// Self-contained animated demo (no gif asset): a faux Command Center risk row
// with a cursor that repeatedly taps the "Investigate →" button, so users learn
// the drill action.
function InvestigateHint() {
  return (
    <div className="relative w-full max-w-md select-none">
      <style>{`
        @keyframes cc-tap {
          0%   { transform: translate(20px, 16px); opacity: 0; }
          18%  { transform: translate(0,0);        opacity: 1; }
          46%  { transform: translate(0,0);        opacity: 1; }
          53%  { transform: translate(1px,2px) scale(.82); }
          61%  { transform: translate(0,0) scale(1); }
          100% { transform: translate(0,0);        opacity: 1; }
        }
        @keyframes cc-ring {
          0%,46% { border-color: rgba(96,165,250,0); opacity: 0; transform: scale(.9); }
          56%    { border-color: rgba(96,165,250,.8); opacity: 1; transform: scale(1); }
          82%,100%{ border-color: rgba(96,165,250,0); opacity: 0; transform: scale(1.18); }
        }
        .cc-cursor { animation: cc-tap 2.6s ease-in-out infinite; }
        .cc-target { position: relative; }
        .cc-target::after {
          content: ""; position: absolute; inset: -5px -8px; border-radius: 8px;
          border: 2px solid rgba(96,165,250,0); animation: cc-ring 2.6s ease-out infinite;
        }
      `}</style>

      <p className="text-[10px] uppercase tracking-wide text-gray-600 mb-1.5 text-left">Command Center → click Investigate</p>
      <div className="rounded-lg border border-gray-700 bg-gray-900 px-4 py-3 flex items-center gap-3 text-xs">
        <span className="font-bold text-sm font-mono text-white">37%</span>
        <span className="px-2 py-0.5 rounded border text-[10px] font-mono uppercase tracking-wide bg-green-950 border-green-800 text-green-400">Normal</span>
        <span className="text-gray-300 font-mono">Langchain Agent</span>
        <span className="cc-target ml-auto text-blue-400 font-medium">Investigate →</span>
      </div>

      {/* cursor pinned near the Investigate button */}
      <svg className="cc-cursor absolute right-3 -bottom-1 w-5 h-5" viewBox="0 0 24 24"
        fill="white" stroke="#1f2937" strokeWidth="1" style={{ filter: "drop-shadow(0 1px 2px rgba(0,0,0,.6))" }}>
        <path d="M4 2 L4 18 L8.2 14 L11 21 L13.2 20.1 L10.4 13.2 L16 13 Z" />
      </svg>
    </div>
  );
}

// ── Verdict banner ────────────────────────────────────────────────────────────
function VerdictBanner({ session }: { session: RiskSession }) {
  return (
    <div className={`rounded-lg border p-4 ${insightBg(session.insight)}`}>
      <div className="flex items-center gap-3 mb-2">
        <span className="font-bold text-lg font-mono text-white">{(session.risk_score * 100).toFixed(0)}%</span>
        {insightLabel(session.insight)}
        <span className="text-xs text-gray-400">confidence {(session.confidence * 100).toFixed(0)}%</span>
      </div>
      <p className="text-sm text-gray-200 mb-3">{riskVerdict(session)}</p>
      <RiskScoreBar score={session.risk_score} />
      {session.reasoning.length > 0 && (
        <div className="flex flex-wrap gap-1.5 mt-3">
          {session.reasoning.map((r, i) => {
            const f = parseFactor(r);
            return (
              <span key={i} className={`px-2 py-0.5 rounded border border-white/10 bg-white/5 text-[10px] font-mono ${f.color}`}>
                {f.icon} {r.replace(/\s*\([+-][\d.]+\)\s*$/, "")}
              </span>
            );
          })}
        </div>
      )}
    </div>
  );
}

export function Investigate() {
  const { focus, clearFocus, setView, highlightCount } = useNavigation();
  const [sub, setSub] = useState<SubView>("sequence");
  const [trace, setTrace] = useState<TimelineSession | null>(null);
  const [risk, setRisk]   = useState<RiskSession | null>(null);
  const [sessionId, setSessionId] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  // Resolve the focused entity to a concrete session + agent.
  useEffect(() => {
    if (!focus) { setSessionId(null); setTrace(null); setRisk(null); return; }
    // Telemetry-sourced agents (Copilot/Foundry/M365) have no SDK session trace —
    // open straight onto the Telemetry evidence rather than an empty sequence.
    setSub(focus.source && focus.source !== "custom" ? "telemetry" : "sequence");
    setLoading(true);

    const resolve = async () => {
      let sid = focus.kind === "session" ? focus.id : null;
      // For an agent focus, resolve to its most recent session.
      if (!sid && focus.kind === "agent") {
        const tl = await api.timeline(focus.id, 1).catch(() => null);
        sid = tl?.sessions?.[0]?.session_id ?? null;
      }
      setSessionId(sid);
      if (sid) {
        const t = await api.sessionTrace(sid).catch(() => null);
        setTrace(t);
      }
      // Best-effort verdict lookup.
      const rs = await api.riskSessions(50).catch(() => null);
      setRisk(rs?.sessions.find((s) => s.session_id === sid) ?? null);
    };

    resolve().finally(() => setLoading(false));
  }, [focus]);

  if (!focus) {
    return (
      <div className="flex flex-col items-center justify-center min-h-[28rem] text-center px-8">
        <h2 className="text-lg font-semibold text-gray-300 mb-2">Nothing in focus</h2>
        <p className="text-sm text-gray-500 max-w-md mb-6">
          Pick a risky session from the Command Center to investigate it here
          — its suspicious events will be highlighted in the sequence.
        </p>

        <InvestigateHint />

        <button onClick={() => setView("command")} className="text-sm text-blue-400 hover:underline mt-6">
          ← Back to Command Center
        </button>
      </div>
    );
  }

  const agentId = focus.kind === "agent" ? focus.id : (trace?.agent_id ?? focus.label);

  return (
    <div className="space-y-4">
      {/* Focus header */}
      <div className="flex items-center gap-3 flex-wrap">
        <button onClick={() => setView("command")} className="text-xs text-gray-500 hover:text-gray-300">← Command Center</button>
        <h1 className="text-lg font-semibold">
          Investigating <span className="font-mono text-blue-400">{agentId ?? focus.id}</span>
        </h1>
        {sessionId && <span className="text-xs text-gray-500 font-mono">session {sessionId.slice(0, 18)}…</span>}
        {highlightCount > 0 && (
          <span className="text-[10px] px-2 py-0.5 rounded-full bg-red-950 border border-red-800 text-red-400">
            {highlightCount} flagged
          </span>
        )}
        <button onClick={clearFocus} className="ml-auto text-xs text-gray-500 hover:text-gray-300">clear ×</button>
      </div>

      {/* Verdict */}
      {risk && <VerdictBanner session={risk} />}

      {/* Sub-view switch */}
      <div className="flex gap-0.5 border-b border-gray-800">
        {SUB_VIEWS.map((v) => (
          <button
            key={v.id}
            onClick={() => setSub(v.id)}
            className={`px-4 py-2 text-sm font-medium border-b-2 transition-colors ${
              sub === v.id ? "border-blue-500 text-blue-400" : "border-transparent text-gray-500 hover:text-gray-300"
            }`}
          >
            {v.label}
          </button>
        ))}
      </div>

      {loading ? (
        <div className="text-gray-500 text-sm p-8 flex gap-2">
          <span className="animate-spin text-blue-400">⟳</span> Loading session…
        </div>
      ) : (
        <div>
          {sub === "sequence" && (trace
            ? <SequenceLane events={trace.events} />
            : <div className="text-gray-500 text-sm p-8 italic">No session trace available.</div>)}
          {sub === "reasoning" && (sessionId
            ? <ChainOfThought sessionId={sessionId} />
            : <div className="text-gray-500 text-sm p-8 italic">No session to reconstruct.</div>)}
          {sub === "telemetry" && <TelemetryDashboard agentName={agentId} source={(focus.source as AgentSource | undefined)} />}
          {sub === "memory" && <MemoryMonitor agentId={agentId} compact />}
          {sub === "tools"  && <ToolsView agentId={agentId} />}
        </div>
      )}
    </div>
  );
}

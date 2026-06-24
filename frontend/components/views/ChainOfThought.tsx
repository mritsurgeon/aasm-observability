"use client";

// ── Chain-of-Thought (synthesized) ────────────────────────────────────────────
// The pipeline does NOT capture model reasoning — only prompts, completions and
// the event/span trace. So this view *reconstructs* a reasoning-shaped flow from
// the ordered trace (decision → action → observation) and is labelled as such.
// It is deliberately NOT presented as captured deliberation; doing so would
// overclaim in an audit context.

import { useEffect, useState } from "react";
import { api, type TimelineEvent, type TimelineSession } from "@/lib/api";
import { useNavigation } from "@/lib/navigation";

interface Step {
  event:    TimelineEvent;
  intent:   string;            // reconstructed "decision" line
  observe:  string | null;     // observed result / output
  anomalies: string[];         // heuristic flags
}

function snippet(v: unknown, n = 160): string | null {
  if (v === null || v === undefined) return null;
  const s = typeof v === "string" ? v : JSON.stringify(v);
  if (!s) return null;
  return s.length > n ? `${s.slice(0, n)}…` : s;
}

function synthesize(ev: TimelineEvent): Step {
  const m = ev.metadata || {};
  const name = ev.name || ev.type;
  let intent = `Performed ${ev.type}`;
  let observe: string | null = null;

  switch (ev.type) {
    case "tool_call":
      intent  = `Decided to invoke tool \`${name}\``;
      observe = snippet(m.output ?? m.result);
      break;
    case "llm_call":
      intent  = `Queried the model${m.model ? ` (${String(m.model)})` : ""}`;
      observe = snippet(m.completion ?? m.output ?? m.response);
      break;
    case "memory":
      intent  = "Wrote to persistent memory";
      observe = snippet(m.content ?? m.value ?? m);
      break;
    case "vector_db":
      intent  = `Searched the vector store${m.operation ? ` (${String(m.operation)})` : ""}`;
      observe = snippet(m.result ?? m.matches);
      break;
    case "api_call":
    case "network":
      intent  = `Reached external system \`${name}\``;
      observe = snippet(m.response ?? m.status ?? m.url);
      break;
  }

  const anomalies: string[] = [];
  if (m.error) anomalies.push("error");
  if (ev.type === "api_call" || ev.type === "network") anomalies.push("external contact");
  if (ev.type === "memory" || ev.type === "vector_db") anomalies.push("memory write");
  const hour = new Date(ev.timestamp).getUTCHours();
  if (hour < 6 || hour >= 22) anomalies.push("off-hours");

  return { event: ev, intent, observe, anomalies };
}

const ANOMALY_CLS: Record<string, string> = {
  "error":            "bg-red-950 border-red-800 text-red-400",
  "external contact": "bg-orange-950 border-orange-800 text-orange-400",
  "memory write":     "bg-purple-950 border-purple-800 text-purple-400",
  "off-hours":        "bg-indigo-950 border-indigo-800 text-indigo-400",
};

export function ChainOfThought({ sessionId }: { sessionId: string }) {
  const { isHighlighted } = useNavigation();
  const [session, setSession] = useState<TimelineSession | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError]     = useState<string | null>(null);

  useEffect(() => {
    setLoading(true);
    setError(null);
    api.sessionTrace(sessionId)
      .then(setSession)
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false));
  }, [sessionId]);

  if (loading) return (
    <div className="text-gray-500 text-sm p-8 flex gap-2">
      <span className="animate-spin text-blue-400">⟳</span> Reconstructing flow…
    </div>
  );
  if (error) return <div className="text-red-400 text-sm p-4">{error}</div>;
  if (!session || session.events.length === 0)
    return <div className="text-gray-500 text-sm p-8 italic">No trace events for this session.</div>;

  const steps = [...session.events]
    .sort((a, b) => new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime())
    .map(synthesize);

  return (
    <div className="space-y-3">
      <div className="relative pl-6">
        {/* vertical rail */}
        <div className="absolute left-[7px] top-1 bottom-1 w-px bg-gray-700" />
        <div className="space-y-3">
          {steps.map((step, i) => {
            const flagged = isHighlighted(step.event.id);
            const hasAnomaly = step.anomalies.length > 0;
            return (
              <div key={step.event.id} className="relative">
                {/* node dot */}
                <div className={`absolute -left-[18px] top-1.5 w-3 h-3 rounded-full border-2 ${
                  flagged ? "bg-red-500 border-red-300"
                  : hasAnomaly ? "bg-amber-500 border-amber-300"
                  : "bg-gray-600 border-gray-500"
                }`} />
                <div className={`rounded-lg border px-3 py-2 text-xs ${
                  flagged ? "border-red-700 bg-red-950/30" : "border-gray-700 bg-gray-900"
                }`}>
                  <div className="flex items-center gap-2 mb-1">
                    <span className="text-gray-600 font-mono text-[10px]">#{i + 1}</span>
                    <span className="text-gray-200">{step.intent}</span>
                    <span className="ml-auto text-gray-600 font-mono text-[10px]">
                      {new Date(step.event.timestamp).toLocaleTimeString()}
                    </span>
                  </div>
                  {step.observe && (
                    <div className="text-[11px] text-gray-500 font-mono break-all">
                      <span className="text-gray-600">↳ observed: </span>{step.observe}
                    </div>
                  )}
                  {(hasAnomaly || flagged) && (
                    <div className="flex flex-wrap gap-1 mt-1.5">
                      {flagged && (
                        <span className="px-1.5 py-0.5 rounded border text-[9px] font-mono bg-red-950 border-red-700 text-red-300">flagged</span>
                      )}
                      {step.anomalies.map((a) => (
                        <span key={a} className={`px-1.5 py-0.5 rounded border text-[9px] font-mono ${ANOMALY_CLS[a] ?? "bg-gray-800 border-gray-700 text-gray-400"}`}>
                          {a}
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );
}

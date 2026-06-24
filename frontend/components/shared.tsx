"use client";

// ── Shared presentational helpers ─────────────────────────────────────────────
// Extracted from the old monolithic page.tsx so Command Center, Investigate and
// the individual views can all reuse them.

import type { ReactNode } from "react";
import { ClientTime } from "@/components/ClientTime";
import type { WsEvent, EventRecord } from "@/lib/api";

// ── Dashboard panel ───────────────────────────────────────────────────────────
// Fixed header + internally scrollable body. The parent grid cell sets the height
// (e.g. `h-[420px]`); the body scrolls so the page itself doesn't grow unbounded.
export function Panel({
  title, subtitle, action, children, className = "", bodyClassName = "",
}: {
  title: string;
  subtitle?: ReactNode;
  action?: ReactNode;
  children: ReactNode;
  className?: string;
  bodyClassName?: string;
}) {
  return (
    <div className={`bg-gray-900 border border-gray-700 rounded-lg flex flex-col overflow-hidden ${className}`}>
      <div className="px-4 py-2 border-b border-gray-700 flex items-center gap-2 flex-shrink-0">
        <span className="text-sm font-medium text-gray-300">{title}</span>
        {subtitle && <span className="text-xs text-gray-600">{subtitle}</span>}
        {action && <div className="ml-auto flex items-center gap-2">{action}</div>}
      </div>
      <div className={`flex-1 min-h-0 overflow-y-auto ${bodyClassName}`}>{children}</div>
    </div>
  );
}

export const TYPE_COLORS: Record<string, string> = {
  tool_call: "text-yellow-400",
  llm_call:  "text-blue-400",
  memory:    "text-purple-400",
  api_call:  "text-green-400",
  network:   "text-orange-400",
  vector_db: "text-cyan-400",
};

// Column 1 chip: platform/source for agent_interaction rows, or the event kind.
const SOURCE_CHIP: Record<string, string> = {
  m365:    "text-orange-300 border-orange-500/40 bg-orange-500/10",
  studio:  "text-purple-300 border-purple-500/40 bg-purple-500/10",
  foundry: "text-blue-300 border-blue-500/40 bg-blue-500/10",
  custom:  "text-emerald-300 border-emerald-500/40 bg-emerald-500/10",
};
const SOURCE_LABEL: Record<string, string> = {
  m365: "M365", studio: "Studio", foundry: "Foundry", custom: "Custom",
};
const TYPE_CHIP: Record<string, { label: string; cls: string }> = {
  tool_call: { label: "Tool",    cls: "text-yellow-300 border-yellow-500/40 bg-yellow-500/10" },
  llm_call:  { label: "LLM",     cls: "text-blue-300 border-blue-500/40 bg-blue-500/10" },
  memory:    { label: "Memory",  cls: "text-purple-300 border-purple-500/40 bg-purple-500/10" },
  api_call:  { label: "API",     cls: "text-green-300 border-green-500/40 bg-green-500/10" },
  network:   { label: "Network", cls: "text-orange-300 border-orange-500/40 bg-orange-500/10" },
  vector_db: { label: "Vector",  cls: "text-cyan-300 border-cyan-500/40 bg-cyan-500/10" },
};
export const NEUTRAL_CHIP = "text-gray-400 border-gray-600 bg-gray-700/30";

export function streamChip(ev: WsEvent): { label: string; cls: string } {
  if (ev.type === "agent_interaction") {
    const src = String(ev.data?.source ?? "custom");
    return { label: SOURCE_LABEL[src] ?? src, cls: SOURCE_CHIP[src] ?? NEUTRAL_CHIP };
  }
  return TYPE_CHIP[ev.type] ?? { label: ev.type, cls: NEUTRAL_CHIP };
}

const OP_LABEL: Record<string, string> = {
  CopilotInteraction: "Interaction",
  DialogTurn:         "Dialog turn",
  chat_message:       "chat msg",
  llm_response:       "response",
};
export function streamOp(ev: WsEvent): string {
  const n = ev.data?.name ?? ev.data?.agent_name ?? ev.data?.agent_id ?? "—";
  const s = String(n);
  return OP_LABEL[s] ?? s;
}

// ── Empty state ────────────────────────────────────────────────────────────────
export function EmptyState() {
  return (
    <div className="flex flex-col items-center justify-center h-80 text-center px-8">
      <div className="w-16 h-16 rounded-full bg-gray-800 border-2 border-dashed border-gray-600 flex items-center justify-center mb-4">
        <svg className="w-7 h-7 text-gray-500" fill="none" stroke="currentColor" viewBox="0 0 24 24">
          <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={1.5}
            d="M13 10V3L4 14h7v7l9-11h-7z" />
        </svg>
      </div>
      <h2 className="text-lg font-semibold text-gray-300 mb-2">No data yet</h2>
      <p className="text-sm text-gray-500 max-w-md mb-6">
        Connect an agent to start observing activity. ARSP captures tool calls, LLM interactions,
        memory writes, and API calls automatically.
      </p>
      <div className="bg-gray-800 border border-gray-700 rounded-lg p-4 text-left max-w-lg w-full">
        <p className="text-xs text-gray-400 font-semibold mb-2 uppercase tracking-wide">Quick start</p>
        <pre className="text-xs text-green-400 font-mono leading-relaxed">{`pip install ./sdk

import arsp_sdk as arsp
arsp.init(
  agent_id="my-agent",
  endpoint="http://localhost:8000"
)

# Your existing agent code — no changes needed`}</pre>
      </div>
    </div>
  );
}

// ── Event detail panel ───────────────────────────────────────────────────────
export function EventDetail({ event, onClose }: { event: WsEvent | EventRecord; onClose: () => void }) {
  const data      = "data" in event ? event.data : event;
  const metadata  = (data.metadata ?? data) as Record<string, unknown>;
  const type      = event.type;
  const name      = (data.name ?? (event as EventRecord).name ?? "—") as string;
  const agentId   = (data.agent_id ?? (event as EventRecord).agent_id ?? "—") as string;
  const sessionId = (data.session_id ?? (event as EventRecord).session_id ?? "") as string;

  return (
    <div className="bg-gray-900 border border-gray-700 rounded-lg p-4 text-xs">
      <div className="flex items-center justify-between mb-3">
        <div className="flex items-center gap-2">
          <span className={`font-mono font-semibold ${TYPE_COLORS[type] || "text-gray-400"}`}>{type}</span>
          <span className="text-gray-300 font-mono">{name}</span>
        </div>
        <button onClick={onClose} className="text-gray-500 hover:text-gray-300 text-base leading-none">×</button>
      </div>
      <div className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-[11px] mb-3">
        <span className="text-gray-500 font-mono">agent</span>
        <span className="text-gray-300 font-mono">{agentId}</span>
        {sessionId && (
          <>
            <span className="text-gray-500 font-mono">session</span>
            <span className="text-gray-400 font-mono truncate">{sessionId}</span>
          </>
        )}
        <span className="text-gray-500 font-mono">time</span>
        <span className="text-gray-400 font-mono">
          <ClientTime date={event.timestamp} />
        </span>
      </div>
      {Object.keys(metadata).length > 0 && (
        <pre className="text-[10px] text-gray-400 bg-gray-800 rounded p-2 overflow-auto max-h-48 font-mono">
          {JSON.stringify(metadata, null, 2)}
        </pre>
      )}
    </div>
  );
}

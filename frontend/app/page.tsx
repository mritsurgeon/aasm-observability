"use client";

// ── Dashboard shell ───────────────────────────────────────────────────────────
// Three zoom levels of one investigation + Settings:
//   Command Center (macro) → Investigate (meso) → event detail (micro)
//   Graph (2D/3D) is available alongside as the relationship view.
// Navigation/focus lives in NavigationProvider so Command Center can deep-link
// into Investigate with suspicious events pre-highlighted.

import { useEffect, useState } from "react";
import Link from "next/link";
import { useWebSocket } from "@/hooks/useWebSocket";
import { api, type WsEvent } from "@/lib/api";
import { NavigationProvider, useNavigation, type View } from "@/lib/navigation";
import { CommandCenter } from "@/components/CommandCenter";
import { Investigate } from "@/components/Investigate";
import { GraphPanel } from "@/components/GraphPanel";
import { MemoryMonitor } from "@/components/views/MemoryMonitor";
import { ThreatCenter } from "@/components/views/ThreatCenter";

const TABS: { id: View; label: string }[] = [
  { id: "command",     label: "Command Center" },
  { id: "investigate", label: "Investigate" },
  { id: "threats",     label: "Threats" },
  { id: "memory",      label: "Memory" },
  { id: "graph",       label: "Graph" },
];

function DashboardShell() {
  const { view, setView } = useNavigation();
  const { events: wsEvents, connected } = useWebSocket();
  const [seedEvents, setSeedEvents] = useState<WsEvent[]>([]);
  const [seedLoaded, setSeedLoaded] = useState(false);

  // Seed with REST data so the macro view shows before new WS events arrive.
  useEffect(() => {
    api.recentEvents()
      .then((d) => { if (d.events?.length) setSeedEvents(d.events); })
      .catch(() => {})
      .finally(() => setSeedLoaded(true));
  }, []);

  // Prefer live WS events; fall back to REST seed while WS catches up.
  const events = wsEvents.length > 0 ? wsEvents : seedEvents;
  const commandLoading = !seedLoaded && wsEvents.length === 0;
  const agentCount = new Set(events.map((e) => e.data?.agent_id).filter(Boolean)).size;
  const errorCount = events.filter((e) => (e.data?.metadata as Record<string, unknown>)?.error).length;

  return (
    <div className="min-h-screen bg-gray-950 text-gray-100 flex flex-col">
      {/* Top bar */}
      <header className="relative border-b border-gray-800 bg-gray-900 px-6 py-3 flex items-center gap-4">
        <div className="absolute left-1/2 -translate-x-1/2 items-center hidden md:flex">
          <h1 className="text-2xl font-black text-white tracking-wider uppercase drop-shadow-sm">AI Command Center</h1>
        </div>

        <div className="flex items-center gap-2">
          <div className="w-6 h-6 bg-blue-600 rounded flex items-center justify-center">
            <svg className="w-4 h-4 text-white" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                d="M9 12l2 2 4-4m5.618-4.016A11.955 11.955 0 0112 2.944a11.955 11.955 0 01-8.618 3.04A12.02 12.02 0 003 9c0 5.591 3.824 10.29 9 11.622 5.176-1.332 9-6.03 9-11.622 0-1.042-.133-2.052-.382-3.016z" />
            </svg>
          </div>
          <span className="font-bold text-white">ARSP</span>
          <span className="text-gray-500 text-sm hidden sm:block">Agent Observability Platform</span>
        </div>

        <div className="ml-auto flex items-center gap-3 text-xs">
          <div className="flex items-center gap-1.5">
            <span className={`w-2 h-2 rounded-full ${connected ? "bg-green-400 animate-pulse" : "bg-red-500"}`} />
            <span className="text-gray-500">{connected ? "live" : "reconnecting…"}</span>
          </div>
          {events.length > 0 && (
            <>
              <span className="text-gray-600">|</span>
              <span className="text-gray-500">{events.length} events</span>
              {errorCount > 0 && <span className="text-red-400">{errorCount} errors</span>}
            </>
          )}
          <span className="text-gray-600">|</span>
          <Link
            href="/settings/integrations"
            className="flex items-center gap-1 text-gray-500 hover:text-gray-300 transition-colors"
            title="AI Telemetry integrations"
          >
            <svg className="w-4 h-4" fill="none" stroke="currentColor" viewBox="0 0 24 24">
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2}
                d="M10.325 4.317c.426-1.756 2.924-1.756 3.35 0a1.724 1.724 0 002.573 1.066c1.543-.94 3.31.826 2.37 2.37a1.724 1.724 0 001.065 2.572c1.756.426 1.756 2.924 0 3.35a1.724 1.724 0 00-1.066 2.573c.94 1.543-.826 3.31-2.37 2.37a1.724 1.724 0 00-2.572 1.065c-.426 1.756-2.924 1.756-3.35 0a1.724 1.724 0 00-2.573-1.066c-1.543.94-3.31-.826-2.37-2.37a1.724 1.724 0 00-1.065-2.572c-1.756-.426-1.756-2.924 0-3.35a1.724 1.724 0 001.066-2.573c-.94-1.543.826-3.31 2.37-2.37.996.608 2.296.07 2.572-1.065z" />
              <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M15 12a3 3 0 11-6 0 3 3 0 016 0z" />
            </svg>
            <span className="hidden sm:block">Settings</span>
          </Link>
        </div>
      </header>

      {/* Tab bar */}
      <nav className="border-b border-gray-800 bg-gray-900 px-4 flex gap-0.5">
        {TABS.map((t) => (
          <button key={t.id} onClick={() => setView(t.id)}
            className={`px-4 py-2.5 text-sm font-medium border-b-2 whitespace-nowrap transition-colors ${
              view === t.id ? "border-blue-500 text-blue-400" : "border-transparent text-gray-500 hover:text-gray-300"
            }`}>
            {t.label}
          </button>
        ))}
      </nav>

      {/* Content */}
      <main className="flex-1 p-6 max-w-screen-2xl mx-auto w-full">
        {view === "command"     && <CommandCenter events={events} connected={connected} loading={commandLoading} />}
        {view === "investigate" && <Investigate />}
        {view === "threats"     && (
          <div className="space-y-4">
            <h1 className="text-lg font-semibold">Threat Center</h1>
            <ThreatCenter />
          </div>
        )}
        {view === "memory"      && (
          <div className="space-y-4">
            <h1 className="text-lg font-semibold">Memory Monitor</h1>
            <MemoryMonitor />
          </div>
        )}
        {view === "graph"       && <GraphPanel eventCount={events.length} agentCount={agentCount} />}
      </main>
    </div>
  );
}

export default function Dashboard() {
  return (
    <NavigationProvider>
      <DashboardShell />
    </NavigationProvider>
  );
}

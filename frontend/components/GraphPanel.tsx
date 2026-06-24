"use client";

// ── Graph (2D / 3D) ───────────────────────────────────────────────────────────
// One tab, two renderers over the same data. 2D (React Flow) is the default for
// structured investigation; 3D (WebGL constellation) is a toggle — the wow-factor
// mode for non-technical viewers. Previously these were two separate top-level
// tabs ("graph" + "constellation").

import { useState } from "react";
import { AgentGraph } from "@/components/AgentGraph";
import { GraphVisualization } from "@/components/GraphVisualization";

type Mode = "2d" | "3d";

export function GraphPanel({ eventCount, agentCount }: { eventCount: number; agentCount: number }) {
  const [mode, setMode] = useState<Mode>("2d");

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between">
        <div>
          <h1 className="text-lg font-semibold">
            {mode === "2d" ? "Agent Graph" : "3D Constellation"}
          </h1>
          <p className="text-xs text-gray-500">
            {mode === "2d"
              ? `${agentCount} agents observed · blast-radius view`
              : "WebGL force-graph · interactions + resources overlay"}
          </p>
        </div>

        {/* 2D / 3D toggle */}
        <div className="flex items-center rounded-lg border border-gray-700 bg-gray-900 p-0.5 text-xs font-medium">
          {(["2d", "3d"] as Mode[]).map((m) => (
            <button
              key={m}
              onClick={() => setMode(m)}
              className={`px-3 py-1.5 rounded-md transition-colors ${
                mode === m
                  ? "bg-blue-600 text-white"
                  : "text-gray-400 hover:text-gray-200"
              }`}
            >
              {m === "2d" ? "2D" : "3D"}
            </button>
          ))}
        </div>
      </div>

      {mode === "2d" ? (
        <div className="h-[640px] border border-gray-700 rounded-lg overflow-hidden bg-gray-900">
          <AgentGraph eventCount={eventCount} />
        </div>
      ) : (
        <div className="h-[680px] border border-gray-700 rounded-lg overflow-hidden bg-[#070b14]">
          <GraphVisualization refreshKey={eventCount} />
        </div>
      )}
    </div>
  );
}

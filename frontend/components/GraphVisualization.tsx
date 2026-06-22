"use client";

/**
 * 3D "glowing constellation" graph — a premium WebGL view that renders the
 * agent → session → tool/resource graph plus the unified-telemetry overlay.
 *
 * Lives alongside the existing ReactFlow <AgentGraph/>; the dashboard exposes
 * both as separate tabs so they can be compared.
 */

import { useEffect, useMemo, useRef, useState } from "react";
import dynamic from "next/dynamic";
import { api, ForceGraphData, ForceGraphNode } from "@/lib/api";

// WebGL renderer must be client-only (references window / three.js).
const ForceGraph3DInner = dynamic(() => import("./ForceGraph3DInner"), {
  ssr: false,
  loading: () => <div className="flex items-center justify-center h-full text-gray-500 text-sm">Initializing WebGL…</div>,
});

const LEGEND: Array<[string, string]> = [
  ["Agent", "#60a5fa"], ["Session", "#a78bfa"], ["Interaction", "#f472b6"],
  ["Tool", "#fbbf24"], ["LLMModel", "#34d399"], ["ExternalSystem", "#fb923c"],
  ["Resource", "#22d3ee"], ["User", "#93c5fd"],
];

export function GraphVisualization({ refreshKey = 0 }: { refreshKey?: number }) {
  const [data, setData]       = useState<ForceGraphData | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError]     = useState<string | null>(null);
  const [selected, setSelected] = useState<ForceGraphNode | null>(null);
  const [size, setSize]       = useState({ w: 800, h: 600 });
  const wrapRef = useRef<HTMLDivElement>(null);

  // Load constellation data.
  useEffect(() => {
    setLoading(true);
    api.telemetryGraph(800)
      .then((d) => { setData(d); if (d.error) setError(d.error); })
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false));
  }, [refreshKey]);

  // Track container size so the canvas fills its panel responsively.
  useEffect(() => {
    if (!wrapRef.current) return;
    const el = wrapRef.current;
    const ro = new ResizeObserver(() => setSize({ w: el.clientWidth, h: el.clientHeight }));
    ro.observe(el);
    setSize({ w: el.clientWidth, h: el.clientHeight });
    return () => ro.disconnect();
  }, []);

  const isEmpty = useMemo(() => !!data && data.nodes.length === 0, [data]);

  return (
    <div className="relative w-full h-full" ref={wrapRef}>
      {/* Legend */}
      <div className="absolute top-3 left-3 z-10 bg-black/50 backdrop-blur rounded-lg px-3 py-2 border border-gray-700/60">
        <div className="grid grid-cols-2 gap-x-4 gap-y-1">
          {LEGEND.map(([label, color]) => (
            <div key={label} className="flex items-center gap-1.5 text-[10px] text-gray-300">
              <span className="w-2 h-2 rounded-full" style={{ background: color, boxShadow: `0 0 6px ${color}` }} />
              {label}
            </div>
          ))}
        </div>
      </div>

      {/* Counts + hint */}
      {data && !isEmpty && (
        <div className="absolute top-3 right-3 z-10 bg-black/50 backdrop-blur rounded-lg px-3 py-2 border border-gray-700/60 text-[10px] text-gray-400 text-right">
          <div className="font-mono text-gray-200">{data.counts.nodes} nodes · {data.counts.links} links</div>
          <div className="mt-0.5">hover to focus · drag to pin · scroll to zoom</div>
        </div>
      )}

      {/* Selected node detail */}
      {selected && (
        <div className="absolute bottom-3 left-3 z-10 max-w-sm bg-gray-900/85 backdrop-blur rounded-lg p-3 border border-gray-700 text-xs">
          <div className="flex items-center justify-between mb-2">
            <span className="font-mono font-semibold" style={{ color: selected.color }}>{selected.group}</span>
            <button onClick={() => setSelected(null)} className="text-gray-500 hover:text-gray-300 leading-none">×</button>
          </div>
          <div className="text-gray-200 font-mono break-all mb-2">{selected.name}</div>
          <pre className="text-[10px] text-gray-400 bg-gray-800 rounded p-2 overflow-auto max-h-40 font-mono">
            {JSON.stringify(selected.data, null, 2)}
          </pre>
        </div>
      )}

      {/* States */}
      {loading && (
        <div className="absolute inset-0 flex items-center justify-center text-gray-500 text-sm gap-2">
          <span className="animate-spin text-blue-400">⟳</span> Loading constellation…
        </div>
      )}
      {!loading && error && isEmpty && (
        <div className="absolute inset-0 flex items-center justify-center text-red-400 text-sm">{error}</div>
      )}
      {!loading && isEmpty && !error && (
        <div className="absolute inset-0 flex items-center justify-center text-gray-500 text-sm">
          No graph data yet — connect an agent to populate the constellation.
        </div>
      )}

      {/* Renderer */}
      {data && !isEmpty && (
        <ForceGraph3DInner data={data} width={size.w} height={size.h} onSelect={setSelected} />
      )}
    </div>
  );
}

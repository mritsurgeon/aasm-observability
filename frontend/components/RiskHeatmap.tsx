"use client";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import * as d3 from "d3";
import { api, type HeatmapData, type WsEvent } from "@/lib/api";

interface Props {
  eventCount: number;
  /** used to compute the "All" range (earliest event → now) */
  events?: WsEvent[];
}

interface SelectedCell {
  type: string;
  bucket: string;
  count: number;
  error_count: number;
  risk_score: number;
}

const BUCKETS = 24;

const RANGES: { key: string; label: string; minutes: number | null }[] = [
  { key: "1h",  label: "1h",  minutes: 60 },
  { key: "6h",  label: "6h",  minutes: 360 },
  { key: "24h", label: "24h", minutes: 1440 },
  { key: "7d",  label: "7d",  minutes: 10080 },
  { key: "all", label: "All", minutes: null },
];

function fmtRange(mins: number): string {
  if (mins < 90) return `${Math.round(mins)}m`;
  if (mins < 60 * 36) return `${(mins / 60).toFixed(mins % 60 ? 1 : 0)}h`;
  return `${(mins / 1440).toFixed(mins % 1440 ? 1 : 0)}d`;
}

export function RiskHeatmap({ eventCount, events }: Props) {
  const svgRef                  = useRef<SVGSVGElement>(null);
  const [data, setData]         = useState<HeatmapData | null>(null);
  const [loading, setLoading]   = useState(true);
  const [error, setError]       = useState<string | null>(null);
  const [rangeKey, setRangeKey] = useState("all");
  const [selected, setSelected] = useState<SelectedCell | null>(null);
  const lastCountRef            = useRef(-1);

  // "All" spans from the earliest known event to now.
  const earliestTs = useMemo(() => {
    if (!events || events.length === 0) return null;
    let min = Infinity;
    for (const e of events) { const t = new Date(e.timestamp).getTime(); if (t < min) min = t; }
    return Number.isFinite(min) ? min : null;
  }, [events]);

  const rangeMinutes = useMemo(() => {
    if (rangeKey === "all") {
      if (!earliestTs) return 360;
      return Math.max(30, Math.ceil((Date.now() - earliestTs) / 60000) + 5);
    }
    return RANGES.find((r) => r.key === rangeKey)?.minutes ?? 360;
  }, [rangeKey, earliestTs]);

  const bucketMins = Math.max(1, Math.ceil(rangeMinutes / BUCKETS));

  const load = useCallback(async () => {
    try {
      setError(null);
      const d = await api.heatmap(BUCKETS, bucketMins);
      setData(d);
    } catch (e) {
      setError(String(e));
    } finally {
      setLoading(false);
    }
  }, [bucketMins]);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    if (eventCount === lastCountRef.current) return;
    lastCountRef.current = eventCount;
    const t = setTimeout(() => load(), 1500);
    return () => clearTimeout(t);
  }, [eventCount, load]);

  // ── D3 render ──────────────────────────────────────────────────────────────
  useEffect(() => {
    if (!svgRef.current || !data || data.rows.length === 0) return;

    const container = svgRef.current.parentElement!;
    const W      = container.clientWidth || 800;
    const PAD_L  = 92;
    const PAD_R  = 16;
    const PAD_T  = 26;
    const PAD_B  = 40;
    const ROWS   = data.rows.length;
    const COLS   = data.buckets;
    const CELL_H = 36;
    const GAP    = 2;
    const CELL_W = Math.max(20, Math.floor((W - PAD_L - PAD_R) / COLS));
    const H      = PAD_T + ROWS * CELL_H + PAD_B;

    const maxCount = d3.max(data.rows, (r) => d3.max(r.cells, (c) => c.count) ?? 0) ?? 0;

    const riskColor = (risk: number): string => {
      if (risk <= 0) return "#111827";
      if (risk < 0.4) return d3.interpolateRgb("#1e3a8a", "#eab308")(risk / 0.4);
      if (risk < 0.7) return d3.interpolateRgb("#eab308", "#ef4444")((risk - 0.4) / 0.3);
      return "#ef4444";
    };

    const svg = d3.select(svgRef.current);
    svg.selectAll("*").remove();
    svg.attr("width", W).attr("height", H).attr("viewBox", `0 0 ${W} ${H}`);

    // Row banding for readability
    data.rows.forEach((_, ri) => {
      svg.append("rect")
        .attr("x", PAD_L - 4).attr("y", PAD_T + ri * CELL_H)
        .attr("width", W - PAD_L - PAD_R + 8).attr("height", CELL_H)
        .attr("fill", ri % 2 === 0 ? "#0b1220" : "transparent");
    });

    // Column (time) labels — show ~8 evenly spaced
    const step = Math.max(1, Math.ceil(COLS / 8));
    data.bucket_labels.forEach((lbl, ci) => {
      if (ci % step !== 0 && ci !== COLS - 1) return;
      svg.append("text")
        .attr("x", PAD_L + ci * CELL_W + CELL_W / 2)
        .attr("y", PAD_T - 8)
        .attr("text-anchor", "middle")
        .attr("font-size", "9px")
        .attr("fill", "#6b7280")
        .attr("font-family", "monospace")
        .text(lbl);
    });

    data.rows.forEach((row, ri) => {
      const cy = PAD_T + ri * CELL_H;

      svg.append("text")
        .attr("x", PAD_L - 10).attr("y", cy + CELL_H / 2 + 4)
        .attr("text-anchor", "end")
        .attr("font-size", "10px")
        .attr("fill", "#9ca3af")
        .attr("font-family", "monospace")
        .text(row.type);

      row.cells.forEach((cell, ci) => {
        const cx = PAD_L + ci * CELL_W;
        const active = cell.count > 0;
        const fill = active ? riskColor(cell.risk_score) : "#0d1424";
        // intensity by relative volume so busy buckets read darker/denser
        const opacity = active ? 0.45 + 0.55 * (maxCount ? cell.count / maxCount : 1) : 1;

        const rect = svg.append("rect")
          .attr("x", cx + GAP / 2).attr("y", cy + GAP / 2)
          .attr("width", CELL_W - GAP).attr("height", CELL_H - GAP)
          .attr("fill", fill)
          .attr("fill-opacity", opacity)
          .attr("stroke", active ? "#0f172a" : "#0a1120")
          .attr("stroke-width", 1)
          .attr("rx", 3)
          .style("cursor", "pointer");

        rect.append("title").text(
          `${row.type} · ${data.bucket_labels[ci]}\n${cell.count} events · ${cell.error_count} errors · risk ${(cell.risk_score * 100).toFixed(0)}%`,
        );

        if (active) {
          svg.append("text")
            .attr("x", cx + CELL_W / 2).attr("y", cy + CELL_H / 2 + 4)
            .attr("text-anchor", "middle")
            .attr("font-size", "10px")
            .attr("font-weight", "600")
            .attr("fill", cell.risk_score > 0.4 ? "#fee2e2" : "#cbd5e1")
            .attr("pointer-events", "none")
            .text(cell.count);
        }

        rect.on("click", () => setSelected({
          type: row.type, bucket: data.bucket_labels[ci], count: cell.count,
          error_count: cell.error_count, risk_score: cell.risk_score,
        }));
        rect.on("mouseenter", function () {
          d3.select(this).attr("stroke", "#cbd5e1").attr("stroke-width", 1.5);
        }).on("mouseleave", function () {
          d3.select(this).attr("stroke", active ? "#0f172a" : "#0a1120").attr("stroke-width", 1);
        });
      });
    });

    // Legend
    const legendW = 150;
    const legendX = W - PAD_R - legendW;
    const legendY = H - PAD_B + 16;
    const defs = svg.append("defs");
    const grad = defs.append("linearGradient").attr("id", "hm-grad");
    grad.append("stop").attr("offset", "0%").attr("stop-color", "#1e3a8a");
    grad.append("stop").attr("offset", "40%").attr("stop-color", "#eab308");
    grad.append("stop").attr("offset", "70%").attr("stop-color", "#ef4444");
    grad.append("stop").attr("offset", "100%").attr("stop-color", "#ef4444");

    svg.append("rect")
      .attr("x", legendX).attr("y", legendY).attr("width", legendW).attr("height", 8)
      .attr("fill", "url(#hm-grad)").attr("rx", 2);
    svg.append("text").attr("x", legendX).attr("y", legendY + 20)
      .attr("font-size", "9px").attr("fill", "#6b7280").text("low risk");
    svg.append("text").attr("x", legendX + legendW).attr("y", legendY + 20)
      .attr("text-anchor", "end").attr("font-size", "9px").attr("fill", "#6b7280").text("critical");
  }, [data]);

  if (loading) return (
    <div className="flex items-center justify-center h-64 text-gray-500 text-sm gap-2">
      <span className="animate-spin text-blue-400">⟳</span> Loading heatmap…
    </div>
  );

  if (error) return (
    <div className="flex flex-col items-center justify-center h-64 gap-2 text-sm">
      <span className="text-red-400">{error}</span>
      <button onClick={() => load()} className="text-blue-400 hover:underline text-xs">Retry</button>
    </div>
  );

  const hasActivity = data && data.total_events > 0;

  return (
    <div className="space-y-3">
      {/* Time-range controls */}
      <div className="flex items-center gap-2 text-xs text-gray-500 flex-wrap">
        <span className="uppercase tracking-wide text-[10px] font-semibold">Range</span>
        <div className="flex items-center rounded-lg border border-gray-700 bg-gray-900 p-0.5">
          {RANGES.map((r) => (
            <button key={r.key}
              onClick={() => setRangeKey(r.key)}
              className={`px-2.5 py-1 rounded-md transition-colors ${
                rangeKey === r.key ? "bg-blue-600 text-white" : "text-gray-400 hover:text-gray-200"
              }`}>
              {r.label}
            </button>
          ))}
        </div>
        <span className="ml-auto text-gray-500">
          {data?.total_events ?? 0} events · {rangeKey === "all" ? "all time" : fmtRange(rangeMinutes)} · {fmtRange(bucketMins)} buckets
        </span>
        <button onClick={() => load()} className="text-blue-400 hover:underline">Refresh</button>
      </div>

      {!hasActivity ? (
        <div className="flex flex-col items-center justify-center h-48 text-gray-500 text-sm gap-1">
          <span className="text-xl">▦</span>
          <p>No events in {rangeKey === "all" ? "the recorded window" : `the last ${fmtRange(rangeMinutes)}`}.</p>
        </div>
      ) : (
        <div className="w-full overflow-x-auto rounded-lg bg-gray-950 border border-gray-800 p-1">
          <svg ref={svgRef} className="w-full" />
        </div>
      )}

      {selected && (
        <div className="bg-gray-900 border border-gray-700 rounded-lg p-3 text-xs">
          <div className="flex items-center justify-between mb-3">
            <div className="flex items-center gap-2">
              <span className="font-mono font-semibold text-yellow-400">{selected.type}</span>
              <span className="text-gray-500">@ {selected.bucket}</span>
            </div>
            <button onClick={() => setSelected(null)} className="text-gray-500 hover:text-gray-300 text-base">×</button>
          </div>
          <div className="grid grid-cols-3 gap-4">
            <div className="bg-gray-800 rounded p-2 text-center">
              <div className="text-xl font-bold text-gray-200">{selected.count}</div>
              <div className="text-gray-500 mt-0.5">events</div>
            </div>
            <div className="bg-gray-800 rounded p-2 text-center">
              <div className={`text-xl font-bold ${selected.error_count > 0 ? "text-red-400" : "text-gray-400"}`}>
                {selected.error_count}
              </div>
              <div className="text-gray-500 mt-0.5">errors</div>
            </div>
            <div className="bg-gray-800 rounded p-2 text-center">
              <div className={`text-xl font-bold ${
                selected.risk_score >= 0.7 ? "text-red-400" :
                selected.risk_score >= 0.4 ? "text-yellow-400" : "text-green-400"
              }`}>
                {(selected.risk_score * 100).toFixed(1)}%
              </div>
              <div className="text-gray-500 mt-0.5">risk score</div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}

"use client";

/**
 * The actual WebGL renderer for the "glowing constellation" view.
 *
 * Kept in its own module so the container can load it via next/dynamic with
 * `ssr: false` — react-force-graph-3d / three.js reference `window` and cannot
 * be evaluated during server rendering. Splitting it out also lets us hold a
 * real ref to the ForceGraph instance to tune the d3 physics and attach an
 * UnrealBloom pass for the glow.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import ForceGraph3D, { ForceGraphMethods } from "react-force-graph-3d";
import { Vector2 } from "three";
import { UnrealBloomPass } from "three/examples/jsm/postprocessing/UnrealBloomPass.js";
import type { ForceGraphData, ForceGraphNode } from "@/lib/api";

interface Props {
  data:    ForceGraphData;
  width:   number;
  height:  number;
  onSelect?: (node: ForceGraphNode | null) => void;
}

const DIM_NODE = "#243042";
const DIM_LINK = "rgba(80,100,130,0.08)";

export default function ForceGraph3DInner({ data, width, height, onSelect }: Props) {
  // ForceGraphMethods is generic over node/link; loosen to keep the ref simple.
  const fgRef = useRef<ForceGraphMethods | undefined>(undefined);
  const [hoverId, setHoverId] = useState<string | null>(null);

  // Adjacency built from the raw (string-id) links, before the engine swaps
  // link.source/target for live node objects.
  const { neighbors, linkPairs } = useMemo(() => {
    const neighbors = new Map<string, Set<string>>();
    const linkPairs = new Set<string>();
    for (const l of data.links) {
      neighbors.set(l.source, (neighbors.get(l.source) ?? new Set()).add(l.target));
      neighbors.set(l.target, (neighbors.get(l.target) ?? new Set()).add(l.source));
      linkPairs.add(`${l.source}|${l.target}`);
    }
    return { neighbors, linkPairs };
  }, [data.links]);

  // Tune physics for an organic, floating layout + attach bloom for the glow.
  useEffect(() => {
    const fg = fgRef.current;
    if (!fg) return;
    fg.d3Force("charge")?.strength(-140);            // node repulsion
    fg.d3Force("link")?.distance(55).strength(0.4);  // link distance
    const center = fg.d3Force("center") as unknown as { strength?: (n: number) => void } | undefined;
    center?.strength?.(0.06);                        // center gravity

    try {
      // threshold must sit above the background luminance, otherwise the whole
      // (non-black) background blooms and the framebuffer blows out to white.
      const bloom = new UnrealBloomPass(new Vector2(width, height), 0.6, 0.25, 0.35);
      fg.postProcessingComposer().addPass(bloom);
    } catch {
      /* postprocessing unavailable — falls back to flat shading */
    }
  }, []);

  const idOf = (end: string | { id: string }) => (typeof end === "object" ? end.id : end);

  const handleHover = useCallback((node: { id: string } | null) => {
    setHoverId(node ? node.id : null);
    onSelect?.((node as ForceGraphNode) ?? null);
  }, [onSelect]);

  const handleDragEnd = useCallback((node: Record<string, number>) => {
    // Pin the node where it was dropped.
    node.fx = node.x; node.fy = node.y; node.fz = node.z;
  }, []);

  const dimming = hoverId !== null;
  const isLit = (id: string) =>
    !dimming || id === hoverId || neighbors.get(hoverId!)?.has(id);

  return (
    <ForceGraph3D
      ref={fgRef as never}
      width={width}
      height={height}
      graphData={data as never}
      backgroundColor="#070b14"
      showNavInfo={false}
      nodeRelSize={4}
      nodeLabel={(n: ForceGraphNode) => `<div style="font:12px monospace;color:#e5e7eb">
        <b>${n.name}</b><br/><span style="color:#94a3b8">${n.group}</span></div>`}
      nodeColor={(n: ForceGraphNode) => (isLit(n.id) ? n.color : DIM_NODE)}
      nodeOpacity={0.95}
      linkColor={(l: { source: string | { id: string }; target: string | { id: string } }) => {
        if (!dimming) return "rgba(120,160,220,0.35)";
        const pair = `${idOf(l.source)}|${idOf(l.target)}`;
        const lit = linkPairs.has(pair) && (idOf(l.source) === hoverId || idOf(l.target) === hoverId);
        return lit ? "#ffffff" : DIM_LINK;
      }}
      linkWidth={(l: { source: string | { id: string }; target: string | { id: string } }) =>
        dimming && (idOf(l.source) === hoverId || idOf(l.target) === hoverId) ? 1.4 : 0.4}
      linkDirectionalParticles={(l: { source: string | { id: string }; target: string | { id: string } }) =>
        dimming && (idOf(l.source) === hoverId || idOf(l.target) === hoverId) ? 3 : 0}
      linkDirectionalParticleWidth={2}
      onNodeHover={handleHover as never}
      onNodeDragEnd={handleDragEnd as never}
      onNodeClick={((n: ForceGraphNode) => onSelect?.(n)) as never}
      enableNodeDrag
      cooldownTicks={120}
    />
  );
}

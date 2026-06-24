"use client";

// Shared loader for memory writes (chain + memory events + vector_db events),
// merged/deduped and optionally scoped to one agent. Used by the Memory monitor
// and the Command Center memory-health summary so they agree on the same data.

import { useCallback, useEffect, useRef, useState } from "react";
import { api, type EventRecord, type MemoryEntry } from "@/lib/api";
import { useWebSocket } from "@/hooks/useWebSocket";
import type { MemRow } from "@/lib/memoryRisk";

export function useMemoryRows(agentId?: string) {
  const [rows, setRows]       = useState<MemRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError]     = useState<string | null>(null);
  const { events: wsEvents }  = useWebSocket();

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    Promise.all([
      api.memoryChain().catch(() => ({ head_id: null, count: 0, chain: [] })),
      api.queryEvents({ type: "memory",    agent_id: agentId, limit: 200 }).catch(() => [] as EventRecord[]),
      api.queryEvents({ type: "vector_db", agent_id: agentId, limit: 200 }).catch(() => [] as EventRecord[]),
    ])
      .then(([chain, pgEvents, vectorEvents]) => {
        const chainRows: MemRow[] = chain.chain.map((e: MemoryEntry) => ({
          id: e.id, timestamp: e.timestamp, agent_id: e.agent_id,
          key: "memory-chain", payload: e.content, source: "chain" as const, active: e.active,
        }));
        const eventRows: MemRow[] = (pgEvents as EventRecord[]).map((e) => ({
          id: e.id, timestamp: e.timestamp, agent_id: e.agent_id, key: e.name,
          payload: Object.keys(e.metadata).length > 0 ? JSON.stringify(e.metadata) : "(no payload)",
          source: "event" as const,
        }));
        const vectorRows: MemRow[] = (vectorEvents as EventRecord[]).map((e) => ({
          id: e.id, timestamp: e.timestamp, agent_id: e.agent_id,
          key: (e.metadata.operation as string) || e.name,
          payload: JSON.stringify(e.metadata), source: "vectordb" as const,
        }));

        const seen = new Set<string>();
        const merged: MemRow[] = [];
        [...chainRows, ...eventRows, ...vectorRows]
          .filter((r) => !agentId || r.agent_id === agentId)
          .sort((a, b) => new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime())
          .forEach((r) => { if (!seen.has(r.id)) { seen.add(r.id); merged.push(r); } });
        setRows(merged);
      })
      .catch((e) => setError(String(e)))
      .finally(() => setLoading(false));
  }, [agentId]);

  useEffect(() => { load(); }, [load]);

  // Auto-refresh on incoming memory/vector_db WS events.
  const lastTs = useRef<string>("");
  useEffect(() => {
    const latest = [...wsEvents].reverse().find((e) => e.type === "memory" || e.type === "vector_db");
    if (latest && latest.timestamp !== lastTs.current) {
      lastTs.current = latest.timestamp;
      load();
    }
  }, [wsEvents, load]);

  return { rows, loading, error, reload: load };
}

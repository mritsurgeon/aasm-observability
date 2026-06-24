"use client";

// ── Drill / navigation context ────────────────────────────────────────────────
// The IA is three zoom levels (Command Center → Investigate → event detail) plus
// Settings. This context holds the *focused entity* and the *highlight set* so a
// click in Command Center can deep-link into Investigate with the suspicious
// events already flagged. Without this shared state the zoom metaphor is cosmetic.

import {
  createContext,
  useContext,
  useState,
  useCallback,
  useMemo,
  type ReactNode,
} from "react";

export type View = "command" | "investigate" | "threats" | "memory" | "graph";

export type FocusKind = "session" | "agent";

export interface Focus {
  kind: FocusKind;
  /** session_id when kind==="session", agent_id when kind==="agent" */
  id: string;
  /** optional friendly label for headers (e.g. the agent_id behind a session) */
  label?: string;
  /** telemetry source (foundry|studio|m365|custom) — lets Investigate pick a sensible default sub-view */
  source?: string;
}

interface DrillOptions {
  /** event ids to pre-flag in Investigate */
  highlight?: string[];
  /** override the view to land on (defaults to "investigate") */
  view?: View;
}

interface NavContextValue {
  view: View;
  focus: Focus | null;
  setView: (v: View) => void;
  /** Focus an entity and (by default) jump to Investigate with optional highlights. */
  drillTo: (focus: Focus, opts?: DrillOptions) => void;
  clearFocus: () => void;
  isHighlighted: (id: string) => boolean;
  /** number of currently highlighted events — handy for badges */
  highlightCount: number;
}

const NavContext = createContext<NavContextValue | null>(null);

export function NavigationProvider({ children }: { children: ReactNode }) {
  const [view, setView] = useState<View>("command");
  const [focus, setFocus] = useState<Focus | null>(null);
  const [highlighted, setHighlighted] = useState<Set<string>>(() => new Set());

  const drillTo = useCallback((next: Focus, opts: DrillOptions = {}) => {
    setFocus(next);
    setHighlighted(new Set(opts.highlight ?? []));
    setView(opts.view ?? "investigate");
  }, []);

  const clearFocus = useCallback(() => {
    setFocus(null);
    setHighlighted(new Set());
  }, []);

  const isHighlighted = useCallback((id: string) => highlighted.has(id), [highlighted]);

  const value = useMemo<NavContextValue>(
    () => ({
      view,
      focus,
      setView,
      drillTo,
      clearFocus,
      isHighlighted,
      highlightCount: highlighted.size,
    }),
    [view, focus, drillTo, clearFocus, isHighlighted, highlighted.size],
  );

  return <NavContext.Provider value={value}>{children}</NavContext.Provider>;
}

export function useNavigation(): NavContextValue {
  const ctx = useContext(NavContext);
  if (!ctx) throw new Error("useNavigation must be used within a NavigationProvider");
  return ctx;
}

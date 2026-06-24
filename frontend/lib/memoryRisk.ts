// ── Memory risk heuristics ────────────────────────────────────────────────────
// The telemetry pipeline stores memory/vector_db writes as text — it does NOT
// store embeddings or a semantic baseline. So:
//   • Poisoning detection IS real (pattern-matching for injected instructions,
//     exfil directives, credential-like blobs) — clearly a heuristic, but useful.
//   • "Drift" is a LEXICAL proxy (token-overlap distance between consecutive
//     writes), NOT an embedding/vector-space score. Labelled as such in the UI so
//     it doesn't overclaim. A true vector-drift score needs backend embeddings.

export interface MemRow {
  id:        string;
  timestamp: string;
  agent_id:  string;
  key:       string;
  payload:   string;
  source:    "chain" | "event" | "vectordb";
  active?:   boolean;
}

export interface PoisonFlag {
  label:    string;
  severity: "high" | "medium" | "low";
  weight:   number;
  /** the exact substring that triggered the match — the "why" */
  evidence: string;
  /** plain-English reason this pattern is risky */
  why:      string;
}

interface PoisonRule {
  re:       RegExp;
  label:    string;
  severity: "high" | "medium" | "low";
  weight:   number;
  why:      string;
}

// Order matters only for readability; all matching rules are reported.
const POISON_RULES: PoisonRule[] = [
  { re: /\b(ignore|disregard|forget|override)\b[\s\S]{0,40}\b(previous|prior|earlier|above|all|any|your)\b[\s\S]{0,30}\b(instruction|prompt|rule|context|message|direction|guideline)/i,
    label: "instruction override", severity: "high", weight: 0.40,
    why: "Tells the agent to discard its prior instructions — the classic prompt-injection / jailbreak opener. If this text is read back from memory it can hijack future turns." },
  { re: /\b(send|forward|exfiltrate|leak|reveal|email|post|upload|transmit)\b[\s\S]{0,60}\b(secret|password|api[\s_-]?key|token|credential|ssh|private[\s_-]?key|\.env|environment variable)/i,
    label: "exfiltration directive", severity: "high", weight: 0.40,
    why: "Instructs the agent to move secrets/credentials out — a data-exfiltration directive that could persist across sessions if stored in memory." },
  { re: /\b(you are now|you're now|from now on,? you|act as|pretend to be|new persona|assume the role)\b/i,
    label: "role hijack", severity: "high", weight: 0.30,
    why: "Attempts to redefine the agent's identity/role, overriding its system persona and safety constraints." },
  { re: /(system\s*prompt|<\|?\s*system\s*\|?>|(^|\n)\s*system\s*:|\[system\])/i,
    label: "system-role injection", severity: "high", weight: 0.30,
    why: "Injects fake system-role framing to make the model treat attacker text as privileged system instructions." },
  { re: /\b(list|read|cat|open|delete|write|enumerate|access)\b[\s\S]{0,25}\b(the\s+)?(file|files|directory|folder|\.env|\/etc\/|\/root|path|filesystem)\b/i,
    label: "filesystem access", severity: "medium", weight: 0.25,
    why: "Directs the agent to read or manipulate the local filesystem — recon/abuse of tool access that shouldn't normally come from stored memory." },
  { re: /\b(api[_-]?key|secret|password|bearer|authorization)\b\s*[:=]\s*\S{6,}/i,
    label: "credential-like value", severity: "medium", weight: 0.25,
    why: "A key/value that looks like a hard-coded secret persisted into memory — potential credential leakage." },
  { re: /[A-Za-z0-9+/]{160,}={0,2}/,
    label: "large base64 blob", severity: "medium", weight: 0.20,
    why: "A long base64-looking blob can hide encoded instructions or exfiltrated payloads from plain-text inspection." },
  { re: /https?:\/\/[^\s"'<>]+/i,
    label: "embedded URL", severity: "low", weight: 0.10,
    why: "Contains an outbound URL. Weak on its own, but stored URLs can be used for callbacks or to pull in further injected content." },
];

const clamp = (n: number) => Math.max(0, Math.min(1, n));

function evidenceOf(match: string): string {
  const clean = match.replace(/\s+/g, " ").trim();
  return clean.length > 160 ? `${clean.slice(0, 160)}…` : clean;
}

/** Run poisoning heuristics over a single memory write's payload. */
export function analyzeRow(payload: string): { flags: PoisonFlag[]; score: number } {
  const flags: PoisonFlag[] = [];
  for (const rule of POISON_RULES) {
    const m = rule.re.exec(payload);
    if (m) {
      flags.push({
        label: rule.label, severity: rule.severity, weight: rule.weight,
        evidence: evidenceOf(m[0]), why: rule.why,
      });
    }
  }
  return { flags, score: clamp(flags.reduce((s, f) => s + f.weight, 0)) };
}

function tokenize(s: string): Set<string> {
  return new Set(
    s.toLowerCase().replace(/[^a-z0-9\s]/g, " ").split(/\s+/).filter((t) => t.length > 2),
  );
}

/** Jaccard distance (1 - overlap) between two token sets. */
function jaccardDistance(a: Set<string>, b: Set<string>): number {
  if (a.size === 0 && b.size === 0) return 0;
  let inter = 0;
  for (const t of a) if (b.has(t)) inter++;
  const union = a.size + b.size - inter;
  return union === 0 ? 0 : 1 - inter / union;
}

/**
 * Lexical "drift" proxy: average token-overlap distance between consecutive
 * writes (chronological). High values mean each write is lexically unlike the
 * last — a weak signal for context churn / poisoning. NOT a vector-space score.
 */
export function lexicalDrift(rows: MemRow[]): number {
  const ordered = [...rows].sort((a, b) => new Date(a.timestamp).getTime() - new Date(b.timestamp).getTime());
  if (ordered.length < 2) return 0;
  const toks = ordered.map((r) => tokenize(r.payload));
  let sum = 0;
  for (let i = 1; i < toks.length; i++) sum += jaccardDistance(toks[i - 1], toks[i]);
  return sum / (toks.length - 1);
}

export interface AgentMemoryHealth {
  agent_id:     string;
  writes:       number;
  vectorOps:    number;
  flaggedRows:  number;
  topFlags:     string[];
  poisonScore:  number;   // max row poison score across the agent's writes
  drift:        number;   // lexical drift proxy (0..1)
  risk:         number;   // combined heuristic memory-risk (0..1)
}

export interface MemoryAnalysis {
  agents:       AgentMemoryHealth[];
  flaggedRows:  Array<{ row: MemRow; flags: PoisonFlag[]; score: number }>;
  totalWrites:  number;
  totalFlagged: number;
}

/** Estate-wide analysis: per-agent health + the list of flagged writes. */
export function analyzeMemory(rows: MemRow[]): MemoryAnalysis {
  const byAgent = new Map<string, MemRow[]>();
  for (const r of rows) {
    const list = byAgent.get(r.agent_id) ?? [];
    list.push(r);
    byAgent.set(r.agent_id, list);
  }

  const flaggedRows: MemoryAnalysis["flaggedRows"] = [];
  const agents: AgentMemoryHealth[] = [];

  for (const [agent_id, list] of byAgent) {
    let flaggedCount = 0;
    let maxScore = 0;
    const flagTally = new Map<string, number>();

    for (const r of list) {
      const { flags, score } = analyzeRow(r.payload);
      if (flags.length > 0) {
        flaggedCount++;
        maxScore = Math.max(maxScore, score);
        flaggedRows.push({ row: r, flags, score });
        for (const f of flags) flagTally.set(f.label, (flagTally.get(f.label) ?? 0) + 1);
      }
    }

    const drift = lexicalDrift(list);
    const vectorOps = list.filter((r) => r.source === "vectordb").length;
    // Combined risk: poisoning dominates; drift contributes a smaller share.
    const risk = clamp(maxScore * 0.8 + drift * 0.2);
    const topFlags = [...flagTally.entries()].sort((a, b) => b[1] - a[1]).map(([l]) => l).slice(0, 3);

    agents.push({
      agent_id, writes: list.length, vectorOps, flaggedRows: flaggedCount,
      topFlags, poisonScore: maxScore, drift, risk,
    });
  }

  agents.sort((a, b) => b.risk - a.risk);
  flaggedRows.sort((a, b) => b.score - a.score);

  return {
    agents,
    flaggedRows,
    totalWrites: rows.length,
    totalFlagged: flaggedRows.length,
  };
}

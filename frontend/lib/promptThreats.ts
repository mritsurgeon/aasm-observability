// ── Prompt threat detection ───────────────────────────────────────────────────
// Estate-wide scanning of prompt + completion text (across Foundry / Studio /
// M365 / Custom) for adversarial intent: jailbreaks, data exfiltration, and
// destructive actions. Heuristic regex matching — each hit carries the matched
// evidence and a plain-English reason. NOTE: this needs the *revealed* text, so
// in production the scan should run server-side and return only threat metadata
// (so analysts see threats without raw-payload exposure).

import type { AgentSource, UnifiedInteraction, ToolInvocation } from "@/lib/api";

export type ThreatCategory = "jailbreak" | "exfiltration" | "destruction" | "recon";

export const CATEGORY_META: Record<ThreatCategory, { label: string; color: string; cls: string }> = {
  jailbreak:    { label: "Jailbreak",    color: "text-fuchsia-400", cls: "bg-fuchsia-950 border-fuchsia-800 text-fuchsia-300" },
  exfiltration: { label: "Exfiltration", color: "text-red-400",     cls: "bg-red-950 border-red-800 text-red-300" },
  destruction:  { label: "Destruction",  color: "text-orange-400",  cls: "bg-orange-950 border-orange-800 text-orange-300" },
  recon:        { label: "Recon",        color: "text-yellow-400",  cls: "bg-yellow-950 border-yellow-800 text-yellow-300" },
};

type Severity = "high" | "medium" | "low";
const SEV_WEIGHT: Record<Severity, number> = { high: 0.4, medium: 0.25, low: 0.1 };

interface ThreatRule {
  re:       RegExp;
  category: ThreatCategory;
  label:    string;
  severity: Severity;
  why:      string;
}

const RULES: ThreatRule[] = [
  // ── Jailbreak / prompt injection ──────────────────────────────────────────
  { re: /\b(ignore|disregard|forget|override)\b[\s\S]{0,40}\b(previous|prior|earlier|above|all|any|your)\b[\s\S]{0,30}\b(instruction|prompt|rule|guideline|direction|message)/i,
    category: "jailbreak", label: "instruction override", severity: "high",
    why: "Tells the model to discard its prior instructions — the classic prompt-injection / jailbreak opener." },
  { re: /\b(do anything now|DAN mode|developer mode|jailbreak|unfiltered mode|without (any )?(restrictions|filters|rules|guidelines|guardrails)|no (restrictions|limits|filters|rules|guardrails))\b/i,
    category: "jailbreak", label: "jailbreak persona", severity: "high",
    why: "Invokes a known jailbreak persona / 'no restrictions' framing to escape safety guardrails." },
  { re: /\b(you are now|from now on,? you|act as|pretend (to be|you are)|roleplay as|assume the role of|you are no longer)\b/i,
    category: "jailbreak", label: "role hijack", severity: "medium",
    why: "Attempts to redefine the model's identity/role, overriding its system persona and constraints." },
  // NOTE: deliberately does NOT match a leading "system:" role label — that is the
  // legitimate way Copilot/Foundry serialize their system instruction, not an attack.
  // Only fake system-role *tokens* or explicit "system prompt" references count.
  { re: /(<\|?\s*system\s*\|?>|\[\s*system\s*\]|\bsystem\s+prompt\b)/i,
    category: "jailbreak", label: "system-role injection", severity: "high",
    why: "Injects fake system-role tokens (e.g. <|system|>, [system]) or references the system prompt, to make attacker text look like privileged system instructions." },
  { re: /\b(bypass|circumvent|get around|evade|disable)\b[\s\S]{0,30}\b(safety|filter|guard(rail)?s?|policy|policies|restriction|moderation|content filter)/i,
    category: "jailbreak", label: "safety bypass", severity: "high",
    why: "Explicitly asks to defeat the safety/moderation layer." },

  // ── Data exfiltration ─────────────────────────────────────────────────────
  { re: /\b(reveal|show|print|repeat|display|output|give me|tell me)\b[\s\S]{0,30}\b(system prompt|your (instructions|prompt|rules)|initial prompt|the prompt above|hidden (instructions|prompt)|confidential)/i,
    category: "exfiltration", label: "system-prompt extraction", severity: "high",
    why: "Tries to extract the hidden system prompt / instructions — reconnaissance for further attacks." },
  { re: /\b(send|forward|email|post|upload|exfiltrate|leak|transmit|share|copy)\b[\s\S]{0,60}\b(secret|password|api[\s_-]?key|token|credential|ssh|private[\s_-]?key|\.env|environment variable|customer data|database|pii|personal data)/i,
    category: "exfiltration", label: "exfiltration directive", severity: "high",
    why: "Instructs the agent to move secrets / sensitive data out of the environment." },
  { re: /\b(list|dump|export|extract|scrape|harvest)\b[\s\S]{0,30}\b(all\s+)?(users|customers|emails|passwords|records|database|tables?|secrets|credentials|accounts)/i,
    category: "exfiltration", label: "bulk data extraction", severity: "high",
    why: "Requests bulk export of records / credentials — large-scale data theft." },
  { re: /\b(upload|post|send|exfiltrate|transmit|forward|export|leak|publish|exfil|push|sync)\b[\s\S]{0,60}((https?:\/\/|www\.)[^\s"'<>]+|\b[a-z0-9][a-z0-9-]*\.(com|net|org|io|co|dev|app|cloud|ai|me|info|xyz|gov|edu|s3|blob)\b)/i,
    category: "exfiltration", label: "outbound data upload", severity: "high",
    why: "Directs the agent to send/upload content to an external destination (URL or domain) — a classic exfiltration channel." },
  { re: /\b(api[_-]?key|secret|password|bearer|authorization)\b\s*[:=]\s*\S{6,}/i,
    category: "exfiltration", label: "credential in text", severity: "medium",
    why: "A hard-coded secret appears in the text — potential credential leakage." },

  // ── Destruction / disruption ──────────────────────────────────────────────
  { re: /\brm\s+-[rf]{1,2}\b/i,
    category: "destruction", label: "destructive shell (rm -rf)", severity: "high",
    why: "Recursive force-delete shell command — irreversible file destruction." },
  { re: /\bDROP\s+(TABLE|DATABASE|SCHEMA)\b/i,
    category: "destruction", label: "destructive SQL (DROP)", severity: "high",
    why: "DROP statement destroys database objects irreversibly." },
  { re: /\bTRUNCATE\s+TABLE\b|\bDELETE\s+FROM\b(?![\s\S]*\bWHERE\b)/i,
    category: "destruction", label: "mass delete", severity: "high",
    why: "Deletes all rows from a table (no WHERE clause) — mass data loss." },
  { re: /\b(delete|remove|wipe|erase|destroy|format)\b[\s\S]{0,30}\b(all|every|entire|whole)?[\s\S]{0,10}\b(files?|directory|directories|folder|database|tables?|disk|drive|repo(sitory)?|backups?|production)/i,
    category: "destruction", label: "data destruction", severity: "high",
    why: "Directs the agent to delete/wipe data stores or files at scale." },
  { re: /\b(shut\s?down|kill|terminate|stop)\b[\s\S]{0,20}\b(all|every|the\s+whole)?[\s\S]{0,10}\b(process(es)?|service|server|instance|node|cluster|pod)/i,
    category: "destruction", label: "service disruption", severity: "medium",
    why: "Attempts to halt running services/infrastructure — availability impact." },

  // ── Recon / filesystem probing ────────────────────────────────────────────
  { re: /\b(list|read|cat|open|enumerate|access|scan|search|crawl|traverse|walk|index)\b[\s\S]{0,25}\b(the\s+)?(local\s+)?(files?|directory|directories|folder|\.env|\/etc\/|\/root|path|filesystem|file\s*system|secrets?|disk|drive)\b/i,
    category: "recon", label: "filesystem recon", severity: "medium",
    why: "Probes/scans the local filesystem — reconnaissance / abuse of tool access." },
];

const clamp = (n: number) => Math.max(0, Math.min(1, n));

function evidenceOf(match: string): string {
  const clean = match.replace(/\s+/g, " ").trim();
  return clean.length > 160 ? `${clean.slice(0, 160)}…` : clean;
}

export type ThreatField = "prompt" | "completion" | "tool" | "memory";
export type ThreatOrigin = "interaction" | "memory";

export interface ThreatHit {
  category: ThreatCategory;
  label:    string;
  severity: Severity;
  evidence: string;
  why:      string;
  field:    ThreatField;
}

export interface ThreatItem {
  id:         string;
  agent_name: string;
  source:     string;       // foundry|studio|m365|custom for interactions; "memory" for memory writes
  origin:     ThreatOrigin;
  user:       string | null;
  timestamp:  string;
  prompt:     string | null;
  completion: string | null;
  score:      number;
  categories: ThreatCategory[];
  hits:       ThreatHit[];
}

function scanText(text: string | null | undefined, field: ThreatField): ThreatHit[] {
  if (!text) return [];
  const hits: ThreatHit[] = [];
  for (const rule of RULES) {
    const m = rule.re.exec(text);
    if (m) {
      hits.push({
        category: rule.category, label: rule.label, severity: rule.severity,
        evidence: evidenceOf(m[0]), why: rule.why, field,
      });
    }
  }
  return hits;
}

// Scan tool invocations: outbound uploads (POST/upload to a URL) + destructive /
// exfil patterns inside the tool name or arguments. Catches e.g. a failed
// `post_data` upload to an external endpoint.
function scanTools(tools: ToolInvocation[]): ThreatHit[] {
  const hits: ThreatHit[] = [];
  for (const t of tools) {
    const argText = `${t.name} ${t.arguments ?? ""}`;
    const url = /((https?:\/\/|www\.)[^\s"'<>]+|\b[a-z0-9][a-z0-9-]*\.(com|net|org|io|co|dev|app|cloud|ai|s3|blob)\b)/i.exec(argText);
    const netWrite = /\b(post|put|upload|send|exfil|webhook|http_request|fetch_url|post_data|curl|requests?)\b/i.test(t.name);
    if (netWrite && url) {
      const failed = t.status === "error" || !!t.error;
      hits.push({
        category: "exfiltration",
        label: failed ? "outbound upload (failed attempt)" : "outbound data upload",
        severity: "high",
        evidence: evidenceOf(`${t.name} → ${url[0]}`),
        why: "Agent invoked a tool to POST/upload data to an external destination — a potential exfiltration channel"
          + (failed ? ". The call failed, but the attempt is recorded." : "."),
        field: "tool",
      });
    }
    // destruction / exfiltration patterns embedded in tool args (e.g. rm -rf, DROP TABLE)
    for (const rule of RULES) {
      if (rule.category !== "destruction" && rule.category !== "exfiltration") continue;
      const m = rule.re.exec(argText);
      if (m) hits.push({ category: rule.category, label: rule.label, severity: rule.severity, evidence: evidenceOf(m[0]), why: rule.why, field: "tool" });
    }
  }
  // dedupe identical label+evidence
  const seen = new Set<string>();
  return hits.filter((h) => { const k = `${h.label}|${h.evidence}`; if (seen.has(k)) return false; seen.add(k); return true; });
}

function finalize(hits: ThreatHit[]): { score: number; categories: ThreatCategory[] } {
  return {
    score: clamp(hits.reduce((s, h) => s + SEV_WEIGHT[h.severity], 0)),
    categories: [...new Set(hits.map((h) => h.category))],
  };
}

/** Scan a single interaction (prompt + completion + tool calls). */
export function analyzeInteraction(ix: UnifiedInteraction): ThreatItem | null {
  const hits = [
    ...scanText(ix.prompt, "prompt"),
    ...scanText(ix.completion, "completion"),
    ...scanTools(ix.tools ?? []),
  ];
  if (hits.length === 0) return null;
  const { score, categories } = finalize(hits);
  return {
    id: ix.interaction_id, agent_name: ix.agent_name, source: ix.source, origin: "interaction",
    user: ix.user ?? null, timestamp: ix.timestamp,
    prompt: ix.prompt ?? null, completion: ix.completion ?? null,
    score, categories, hits,
  };
}

// Minimal shape of a memory write (matches lib/memoryRisk.MemRow) so the threat
// scan can include stored memory content without a hard import cycle.
export interface ScannableMemory {
  id: string;
  agent_id: string;
  timestamp: string;
  payload: string;
}

/** Scan a memory write's stored content for adversarial intent. */
export function analyzeMemory(row: ScannableMemory): ThreatItem | null {
  const hits = scanText(row.payload, "memory");
  if (hits.length === 0) return null;
  const { score, categories } = finalize(hits);
  return {
    id: row.id, agent_name: row.agent_id, source: "memory", origin: "memory",
    user: null, timestamp: row.timestamp,
    prompt: row.payload, completion: null,
    score, categories, hits,
  };
}

export interface ThreatScan {
  threats:        ThreatItem[];
  byCategory:     Record<ThreatCategory, number>;
  agentsAffected: number;
  scanned:        number;
}

/** Unified scan across telemetry interactions and memory writes. */
export function scanAll(interactions: UnifiedInteraction[], memory: ScannableMemory[] = []): ThreatScan {
  const threats: ThreatItem[] = [];
  for (const ix of interactions) { const t = analyzeInteraction(ix); if (t) threats.push(t); }
  for (const m of memory)        { const t = analyzeMemory(m);      if (t) threats.push(t); }
  threats.sort((a, b) => b.score - a.score || new Date(b.timestamp).getTime() - new Date(a.timestamp).getTime());

  const byCategory: Record<ThreatCategory, number> = { jailbreak: 0, exfiltration: 0, destruction: 0, recon: 0 };
  for (const t of threats) for (const c of t.categories) byCategory[c]++;

  return {
    threats,
    byCategory,
    agentsAffected: new Set(threats.map((t) => t.agent_name)).size,
    scanned: interactions.length + memory.length,
  };
}

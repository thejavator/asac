export interface AgentDenial {
  tool: string;
  detail: string;
}

export interface ParsedAgentOutput {
  isReport: boolean;
  markdown: string;
  prettyRaw: string;
  costUsd?: number;
  durationMs?: number;
  numTurns?: number;
  tokens?: number;
  isError?: boolean;
  denials: AgentDenial[];
}

function tryParseJsonObject(raw: string): Record<string, unknown> | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  if (trimmed.startsWith("{")) {
    try {
      const parsed = JSON.parse(trimmed);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        return parsed as Record<string, unknown>;
      }
    } catch {
      // fall through to line-by-line scan
    }
  }
  // Claude CLI sometimes prefixes stdout before the final JSON result line.
  const lines = trimmed.split("\n");
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const line = lines[i]!.trim();
    if (!line.startsWith("{")) continue;
    try {
      const parsed = JSON.parse(line);
      if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
        const obj = parsed as Record<string, unknown>;
        if (obj.type === "result" || typeof obj.result === "string") return obj;
      }
    } catch {
      // ignore non-JSON lines
    }
  }
  return null;
}

function recoverTruncatedResult(raw: string): string | null {
  const idx = raw.indexOf('"result"');
  if (idx < 0) return null;
  const colon = raw.indexOf(":", idx + 8);
  if (colon < 0) return null;
  const startQuote = raw.indexOf('"', colon);
  if (startQuote < 0) return null;
  // Walk string literal until unescaped closing quote (or end of truncated buffer).
  let i = startQuote + 1;
  let escaped = false;
  while (i < raw.length) {
    const ch = raw[i]!;
    if (escaped) {
      escaped = false;
    } else if (ch === "\\") {
      escaped = true;
    } else if (ch === '"') {
      try {
        const decoded = JSON.parse(raw.slice(startQuote, i + 1));
        return typeof decoded === "string" && decoded.trim() ? decoded.trim() : null;
      } catch {
        return null;
      }
    }
    i += 1;
  }
  // Truncated mid-string: best-effort unescape common sequences.
  const partial = raw
    .slice(startQuote + 1)
    .replace(/\\n/g, "\n")
    .replace(/\\t/g, "\t")
    .replace(/\\"/g, '"')
    .replace(/\\\\/g, "\\")
    .trim();
  return partial || null;
}

function extractDenials(raw: unknown): AgentDenial[] {
  if (!Array.isArray(raw)) return [];
  const out: AgentDenial[] = [];
  for (const item of raw) {
    if (!item || typeof item !== "object") continue;
    const rec = item as Record<string, unknown>;
    const tool = typeof rec.tool_name === "string" ? rec.tool_name : "tool";
    const input = rec.tool_input as Record<string, unknown> | undefined;
    const detail =
      typeof input?.command === "string"
        ? input.command
        : typeof input?.path === "string"
          ? input.path
          : input
            ? JSON.stringify(input)
            : "";
    out.push({ tool, detail });
  }
  return out;
}

export function parseAgentOutput(raw: string): ParsedAgentOutput {
  const obj = tryParseJsonObject(raw);
  if (obj && (obj.type === "result" || typeof obj.result === "string")) {
    const resultText = typeof obj.result === "string" ? obj.result.trim() : "";
    const usage = obj.usage as Record<string, unknown> | undefined;
    const tokens =
      usage && typeof usage === "object"
        ? Number(usage.input_tokens ?? 0) +
          Number(usage.output_tokens ?? 0) +
          Number(usage.cache_creation_input_tokens ?? 0) +
          Number(usage.cache_read_input_tokens ?? 0)
        : undefined;
    return {
      isReport: true,
      markdown: resultText || "(Agent completed with empty text output.)",
      prettyRaw: JSON.stringify(obj, null, 2),
      costUsd: typeof obj.total_cost_usd === "number" ? obj.total_cost_usd : undefined,
      durationMs: typeof obj.duration_ms === "number" ? obj.duration_ms : undefined,
      numTurns: typeof obj.num_turns === "number" ? obj.num_turns : undefined,
      tokens: tokens && tokens > 0 ? tokens : undefined,
      isError: Boolean(obj.is_error),
      denials: extractDenials(obj.permission_denials),
    };
  }

  // Handle truncated Claude JSON blobs (e.g. truncated at 256 KiB or 8 KiB audit cap).
  if (raw.trimStart().startsWith("{") && raw.includes('"result"')) {
    const recovered = recoverTruncatedResult(raw);
    if (recovered) {
      return {
        isReport: true,
        markdown: recovered,
        prettyRaw: raw,
        denials: [],
      };
    }
  }

  return {
    isReport: false,
    markdown: raw,
    prettyRaw: raw,
    denials: [],
  };
}

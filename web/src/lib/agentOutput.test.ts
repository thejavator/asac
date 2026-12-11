import { describe, expect, it } from "vitest";
import { parseAgentOutput } from "./agentOutput";

describe("parseAgentOutput", () => {
  it("extracts readable Markdown, spend, and denials from a Claude JSON report (review-output.txt)", () => {
    const raw = JSON.stringify({
      type: "result",
      subtype: "success",
      is_error: false,
      duration_ms: 14200,
      num_turns: 4,
      total_cost_usd: 0.0842,
      usage: { input_tokens: 120, output_tokens: 450, cache_read_input_tokens: 12000 },
      permission_denials: [{ tool_name: "Bash", tool_input: { command: "git push" } }],
      result: "# Review\n\n**Verdict: approve.** All checks passed.",
    });

    const parsed = parseAgentOutput(raw);
    expect(parsed.isReport).toBe(true);
    expect(parsed.markdown).toContain("# Review");
    expect(parsed.markdown).toContain("**Verdict: approve.**");
    expect(parsed.costUsd).toBeCloseTo(0.0842);
    expect(parsed.durationMs).toBe(14200);
    expect(parsed.numTurns).toBe(4);
    expect(parsed.tokens).toBe(12570);
    expect(parsed.denials).toEqual([{ tool: "Bash", detail: "git push" }]);
    expect(parsed.prettyRaw).toContain('\n  "type": "result"');
  });

  it("recovers readable text from a truncated JSON report", () => {
    const truncated = '{"type":"result","result":"# Partial review\\n- Check 1 OK","usage":{"in';
    const parsed = parseAgentOutput(truncated);
    expect(parsed.isReport).toBe(true);
    expect(parsed.markdown).toBe("# Partial review\n- Check 1 OK");
  });

  it("leaves plain text untouched", () => {
    const parsed = parseAgentOutput("plain log line\nsecond line");
    expect(parsed.isReport).toBe(false);
    expect(parsed.markdown).toBe("plain log line\nsecond line");
  });
});

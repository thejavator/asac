import { describe, expect, it } from "vitest";
import { stepLabel } from "./status";

describe("stepLabel", () => {
  it("formats __merge with a PR number when available", () => {
    expect(stepLabel("__merge", "42")).toBe("Merge PR #42");
  });

  it("formats __merge without a PR number", () => {
    expect(stepLabel("__merge")).toBe("Merge PR");
    expect(stepLabel("__merge", null)).toBe("Merge PR");
  });

  it("returns normal step ids unchanged", () => {
    expect(stepLabel("requirements", "42")).toBe("requirements");
    expect(stepLabel("development")).toBe("development");
  });
});

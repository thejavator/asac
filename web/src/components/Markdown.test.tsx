import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Markdown } from "./Markdown";

describe("Markdown", () => {
  it("renders headings, bold, inline code, and nested lists cleanly", () => {
    const sample = [
      "# Review: `apply_discount`",
      "",
      "**Verdict: approve.** Summary with `SPEC.md`.",
      "",
      "- **Remise avant TVA :** ordre des opérations :",
      "  1. validation des entrées ;",
      "  2. `discounted_ht = round(amount_ht, 2)`.",
      "- **`amount_ht < 0` :** lève `ValueError`.",
    ].join("\n");

    const { container } = render(<Markdown>{sample}</Markdown>);
    expect(screen.getByRole("heading").textContent).toBe("Review: apply_discount");
    expect(container.querySelector("ul")).not.toBeNull();
    expect(container.querySelector("ol")).not.toBeNull();
    expect(container.querySelectorAll("code").length).toBeGreaterThanOrEqual(4);
    expect(container.querySelector("strong")?.textContent).toBe("Verdict: approve.");
  });

  it("never creates clickable javascript: links", () => {
    const { container } = render(<Markdown>{"[bad](javascript:alert(1))"}</Markdown>);
    expect(container.querySelector("a")).toBeNull();
  });
});

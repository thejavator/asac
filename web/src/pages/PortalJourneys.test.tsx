import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { TooltipProvider } from "@/components/ui/tooltip";
import { api } from "../api/client";
import { CostsPage } from "./Costs";
import { DecisionRoom } from "./DecisionRoom";
import { MemoryPage } from "./Memory";
import { ProductsPage } from "./Products";
import { RunDetailPage } from "./RunDetail";
import { SpecStudioPage } from "./SpecStudio";
import { buildExplorerItems, DeliverableExplorer } from "../components/DeliverableExplorer";

function wrap(ui: React.ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={qc}>
      <TooltipProvider>{ui}</TooltipProvider>
    </QueryClientProvider>,
  );
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("Portal UI journeys (P0, P2 bis, P3)", () => {
  it("CostsPage renders FinOps KPIs and surfaces unmeasured runs explicitly", async () => {
    vi.spyOn(api, "GET").mockResolvedValue({
      data: {
        window: "30d",
        total_cost_usd: 12.45,
        total_tokens: 950_000,
        total_runs: 10,
        completed_runs: 7,
        failed_runs: 1,
        blocked_runs: 2,
        avg_cost_per_run: 1.56,
        cost_unknown_runs: 2,
        by_day: [{ date: "2026-01-15", cost_usd: 12.45, tokens: 950_000, runs: 10 }],
        by_project: [
          { project_id: "billing-api", name: "Billing API", cost_usd: 12.45, tokens: 950_000, runs: 10, cost_unknown_runs: 2 },
        ],
        by_workflow: [
          {
            pipeline: "sdd-feature",
            cost_usd: 12.45,
            tokens: 950_000,
            runs: 10,
            avg_cost_usd: 1.56,
            cost_unknown_runs: 2,
          },
        ],
      },
      response: new Response(),
    } as never);

    wrap(<CostsPage go={vi.fn()} />);
    expect(await screen.findByText("Billing API")).toBeTruthy();
    expect(screen.getAllByText(/12\.45/).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/2 runs/)).toBeTruthy();
    expect(screen.getByText("sdd-feature")).toBeTruthy();
  });

  it("MemoryPage renders pending notes and triggers approve mutation on click", async () => {
    vi.spyOn(api, "GET").mockResolvedValue({
      data: [
        {
          memory_id: "mem_1",
          project_id: "billing-api",
          scope: "project",
          category: "convention",
          title: "Round VAT on subtotal",
          body: "Always round VAT once on subtotal.",
          source_run_id: "run_1",
          source_step: "review",
          source_sha: null,
          status: "pending",
          decided_by: null,
          decided_at: null,
          review_due_at: null,
          created_at: "2026-01-15T12:00:00Z",
        },
      ],
      response: new Response(),
    } as never);
    const postSpy = vi.spyOn(api, "POST").mockResolvedValue({
      data: { memory_id: "mem_1", status: "approved" },
      response: new Response(),
    } as never);

    wrap(<MemoryPage pid="billing-api" go={vi.fn()} />);
    expect(await screen.findByText("Round VAT on subtotal")).toBeTruthy();
    const approveBtn = screen.getByRole("button", { name: /Approve/i });
    fireEvent.click(approveBtn);
    await waitFor(() => {
      expect(postSpy).toHaveBeenCalledWith(
        "/memory/{memory_id}/approve",
        expect.objectContaining({ params: { path: { memory_id: "mem_1" } } }),
      );
    });
  });

  it("ProductsPage renders topological waves and merge_after lock blockers", async () => {
    vi.spyOn(api, "GET").mockImplementation(((path: string) => {
      if (path === "/products") {
        return Promise.resolve({
          data: [
            {
              id: "commerce-platform",
              name: "Commerce Platform",
              description: "Multi-repo platform",
              repos: [
                { project_id: "billing-api", publishes: ["openapi:billing-v2"], consumes: [], merge_after: [] },
                { project_id: "checkout-web", publishes: [], consumes: ["openapi:billing-v2"], merge_after: ["billing-api"] },
              ],
              waves: { "billing-api": 0, "checkout-web": 1 },
              source_mode: "gitops",
              created_at: "2026-01-15T12:00:00Z",
            },
          ],
          response: new Response(),
        });
      }
      return Promise.resolve({
        data: [
          {
            initiative_id: "init_1",
            product_id: "commerce-platform",
            title: "Add EUR/USD currency",
            request_sha256: "sha256:abcd",
            contract_digest: "sha256:1234",
            status: "running",
            created_by: "Admin",
            created_at: "2026-01-15T12:00:00Z",
            children: [
              {
                project_id: "billing-api",
                run_id: "run_b1",
                wave: 0,
                status: "running",
                pr_url: null,
                merged_sha: null,
                contract_digest_used: "sha256:1234",
                can_merge: true,
                merge_blockers: [],
              },
              {
                project_id: "checkout-web",
                run_id: "run_c1",
                wave: 1,
                status: "running",
                pr_url: null,
                merged_sha: null,
                contract_digest_used: "sha256:1234",
                can_merge: false,
                merge_blockers: ["waiting for billing-api to merge first"],
              },
            ],
          },
        ],
        response: new Response(),
      });
    }) as never);

    wrap(<ProductsPage isAdmin={true} go={vi.fn()} />);
    expect((await screen.findAllByText("Commerce Platform")).length).toBeGreaterThanOrEqual(1);
    expect(await screen.findByText("Add EUR/USD currency")).toBeTruthy();
    expect(screen.getByText(/waiting for billing-api/i)).toBeTruthy();
  });

  it("SpecStudioPage renders live grill-me cost, Ask AI analyst button, and question actions", async () => {
    vi.spyOn(api, "GET").mockImplementation(((path: string) => {
      if (path === "/projects/{pid}/specs") {
        return Promise.resolve({ data: [], response: new Response() });
      }
      if (path === "/projects/{pid}/config") {
        return Promise.resolve({ data: { pipelines: ["sdd-feature"] }, response: new Response() });
      }
      return Promise.resolve({
        data: {
          session: {
            spec_id: "spec_1",
            project_id: "billing-api",
            source_ref: null,
            title: "Tiered discounts",
            spec_level: 3,
            active_skills: ["grill-me", "write-a-prd", "vertical-slice"],
            status: "grilling",
            spec_sha256: null,
            intent_md: "# Intent",
            spec_md: "# Tiered discounts",
            plan_md: "# Plan",
            run_id: null,
            cost_usd: 0.0123,
            created_by: "PO",
            created_at: "2026-01-15T12:00:00Z",
            updated_at: "2026-01-15T12:00:00Z",
          },
          messages: [
            {
              seq: 1,
              spec_id: "spec_1",
              author: "SDD Analyst (readonly · anthropic)",
              role: "agent",
              content: "Checked `app/discounts.py`.",
              at: "2026-01-15T12:00:00Z",
            },
          ],
          questions: [
            {
              question_id: "q1",
              spec_id: "spec_1",
              code: "Q1",
              title: "Discount cap",
              body: "Cap at 100%?",
              owner_role: "product_owner",
              recommendation: "Yes, cap at 100%.",
              status: "open",
              decision: null,
              decided_by: null,
              decided_at: null,
            },
          ],
        },
        response: new Response(),
      });
    }) as never);
    const postSpy = vi.spyOn(api, "POST").mockResolvedValue({ data: {}, response: new Response() } as never);

    wrap(<SpecStudioPage pid="billing-api" specId="spec_1" go={vi.fn()} />);
    expect(await screen.findByText("Discount cap")).toBeTruthy();
    expect(screen.getByText("$0.0123")).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Ask AI analyst/i }));
    await waitFor(() => {
      expect(postSpy).toHaveBeenCalledWith(
        "/projects/{pid}/specs/{spec_id}/grill",
        expect.objectContaining({
          params: { path: { pid: "billing-api", spec_id: "spec_1" } },
          body: { mode: "grill" },
        }),
      );
    });

    fireEvent.click(screen.getByRole("button", { name: /Challenge spec/i }));
    await waitFor(() => {
      expect(postSpy).toHaveBeenCalledWith(
        "/projects/{pid}/specs/{spec_id}/grill",
        expect.objectContaining({
          params: { path: { pid: "billing-api", spec_id: "spec_1" } },
          body: { mode: "challenge" },
        }),
      );
    });
  });

  it("DecisionRoom shows unified SDD Escalations and opens SpecStudio on click", async () => {
    vi.spyOn(api, "GET").mockResolvedValue({
      data: [
        {
          kind: "spec_escalation",
          gate_id: "spec_q2",
          run_id: "spec_1",
          step_id: "Q2",
          type: "sdd_escalation",
          role: "tech_lead",
          status: "pending",
          requested_at: "2026-12-11T12:00:00Z",
          timeout_at: null,
          decided_by: null,
          decided_at: null,
          comment: "Confirm rounding contract",
          can_decide: true,
          project_id: "billing-api",
          project_name: "Billing API",
          pipeline: "sdd",
          urgency: "none",
          checks: [],
          files: [],
          cost_usd: 0,
          spec_id: "spec_1",
          spec_title: "Tiered discounts",
          question_id: "q2",
          question_code: "Q2",
          question_title: "VAT rounding layer",
          escalated_by: "PO",
        },
      ],
      response: new Response(),
    } as never);
    const go = vi.fn();
    wrap(<DecisionRoom go={go} />);
    expect(await screen.findByText("VAT rounding layer")).toBeTruthy();
    expect(screen.getByRole("button", { name: /SDD Escalations \(1\)/i })).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: /^Decide$/i }));
    expect(go).toHaveBeenCalledWith("/p/billing-api/specs/spec_1?question=q2&from=inbox");
  });

  it("RunDetailPage transitions from skeleton to loaded data without hook-order crash (#310)", async () => {
    vi.spyOn(api, "GET").mockResolvedValue({
      data: {
        run: {
          run_id: "run_bootstrap_spec_1",
          pipeline: "bootstrap",
          status: "gate_waiting",
          created_at: "2026-12-11T12:00:00Z",
          steps: [
            { id: "architecture", status: "gate_waiting" },
            { id: "scaffolding", status: "pending" },
          ],
        },
        evidence: [],
        gates: [
          {
            gate_id: "gate_run_bootstrap_spec_1_architecture",
            run_id: "run_bootstrap_spec_1",
            step_id: "architecture",
            type: "human",
            role: "tech_lead",
            status: "pending",
            requested_at: "2026-12-11T12:01:00Z",
            timeout_at: null,
            decided_by: null,
            decided_at: null,
            comment: null,
            can_decide: true,
            subject: "ARCHITECTURE.md",
            action_digest: null,
            expires_at: null,
          },
        ],
        audit: [],
        artifacts: [],
        files: [],
        step_outputs: {},
        spend: { tokens: 0, cost_usd: 0 },
        trigger: null,
        request: null,
        change_request: null,
      },
      response: new Response(),
    } as never);

    wrap(<RunDetailPage pid="demo-day0" runId="run_bootstrap_spec_1" go={vi.fn()} />);
    expect((await screen.findAllByText("run_bootstrap_spec_1")).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByRole("heading", { name: "bootstrap" })).toBeTruthy();
  });

  it("DeliverableExplorer groups files by folder, auto-selects, and renders review-output.txt as Markdown", async () => {
    vi.spyOn(api, "GET").mockImplementation((path: string) => {
      if (path === "/projects/{pid}/runs/{run_id}/files/content") {
        return Promise.resolve({
          data: { name: "app/main.py", size: 28, binary: false, truncated: false, content: "def main():\n    return 42\n" },
          response: new Response(),
        }) as never;
      }
      return Promise.resolve({
        data: {
          name: "review-output.txt",
          size: 180,
          binary: false,
          truncated: false,
          content: JSON.stringify({
            type: "result",
            is_error: false,
            total_cost_usd: 0.05,
            duration_ms: 4200,
            num_turns: 2,
            result: "# Review verdict\n\nAll tests are green.",
          }),
        },
        response: new Response(),
      }) as never;
    });

    const items = buildExplorerItems(
      [{ path: "app/main.py", step_id: "scaffolding", change: "added", commit_sha: "a".repeat(40) }],
      [{ name: "review-output.txt", step_id: "review", size: 180 }],
      (n) => `/dl/${n}`,
    );
    wrap(<DeliverableExplorer pid="demo-day0" runId="r1" items={items} />);

    // Auto-selects first file without needing to click a "View" button
    expect(await screen.findByText("def main():")).toBeTruthy();
    // Clicking review-output.txt renders the extracted Markdown report instead of raw JSON
    fireEvent.click(screen.getByRole("option", { name: /review-output\.txt/i }));
    expect(await screen.findByRole("heading", { name: "Review verdict" })).toBeTruthy();
    expect(screen.getByText("All tests are green.")).toBeTruthy();
  });
});

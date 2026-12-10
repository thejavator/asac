import { useQuery } from "@tanstack/react-query";
import { ArrowRight, CheckCircle2, Clock, ShieldAlert } from "lucide-react";
import { useState } from "react";
import { api, unwrap } from "../api/client";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Checkbox } from "@/components/ui/checkbox";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn } from "@/lib/utils";
import { stepLabel } from "@/lib/status";
import { Crumbs, Empty, ErrorAlert, Page, PageHeader, TableCard } from "../components/app/Page";
import { StatusBadge } from "../components/StatusBadge";
import { dueText, money } from "./decisionView";

/** Full-width Inbox of pending decisions. Clicking any item opens the full RunDetail decision view. */
export function DecisionRoom({ pid, go }: { pid?: string; me?: string; go: (to: string) => void }) {
  const [onlyMine, setOnlyMine] = useState(false);
  const gates = useQuery({
    queryKey: ["decisions", pid ?? "all", onlyMine],
    queryFn: () => unwrap(api.GET("/decisions", { params: { query: { project: pid, mine: onlyMine } } })),
    refetchInterval: 15_000,
  });
  const list = gates.data ?? [];
  const canDecideCount = list.filter((g) => g.can_decide).length;
  const lateCount = list.filter((g) => g.seconds_left != null && g.seconds_left < 0).length;

  const openDecision = (g: (typeof list)[number]) => {
    const from = pid ? "project-inbox" : "inbox";
    go(`/p/${g.project_id}/runs/${g.run_id}?gate=${encodeURIComponent(g.gate_id)}&from=${from}`);
  };

  return (
    <Page wide>
      <Crumbs
        go={go}
        items={[
          { label: "Projects", to: "/" },
          ...(pid ? [{ label: pid, to: `/p/${pid}/runs` }] : []),
          { label: "Inbox" },
        ]}
      />
      <PageHeader
        title="Inbox"
        description={
          pid
            ? "Decisions waiting for human review in this project. Click any item to inspect the run and decide."
            : "Decisions waiting for human review across every project you can see. Click any item to open the run and decide."
        }
        badge={
          gates.data && (
            <div className="flex flex-wrap items-center gap-2">
              <Badge variant="secondary">{list.length} waiting</Badge>
              {canDecideCount > 0 && <StatusBadge state="wait">{canDecideCount} for you</StatusBadge>}
              {lateCount > 0 && <StatusBadge state="bad">{lateCount} overdue</StatusBadge>}
            </div>
          )
        }
        actions={
          <label className="flex items-center gap-2 text-sm">
            <Checkbox checked={onlyMine} onCheckedChange={(v) => setOnlyMine(v === true)} />
            Only what I can sign
          </label>
        }
      />

      {gates.isError && <ErrorAlert title="Could not load Inbox">{gates.error.message}</ErrorAlert>}
      {gates.isPending && <Skeleton className="h-64" />}
      {gates.data && list.length === 0 && (
        <Empty>
          <span className="inline-flex items-center gap-2">
            <CheckCircle2 className="size-4 text-success" />
            Inbox clear — nothing is waiting for a decision.
          </span>
        </Empty>
      )}

      {list.length > 0 && (
        <TableCard
          title="Pending decisions"
          description="Oldest first. Selecting a decision opens the full run detail with checks, deliverables, agent report, and sign-off controls."
        >
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="pl-6">Decision</TableHead>
                {!pid && <TableHead>Project</TableHead>}
                <TableHead>Run & pipeline</TableHead>
                <TableHead>Role</TableHead>
                <TableHead>Checks</TableHead>
                <TableHead>Due</TableHead>
                <TableHead className="text-right">Cost</TableHead>
                <TableHead className="pr-6 text-right">Action</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {list.map((g) => {
                const due = dueText(g.seconds_left);
                const late = g.seconds_left != null && g.seconds_left < 0;
                const passed = g.checks.filter((c) => c.passed).length;
                const failed = g.checks.filter((c) => !c.passed).length;
                return (
                  <TableRow
                    key={g.gate_id}
                    tabIndex={0}
                    role="button"
                    onClick={() => openDecision(g)}
                    onKeyDown={(e) => {
                      if (e.key === "Enter" || e.key === " ") {
                        e.preventDefault();
                        openDecision(g);
                      }
                    }}
                    className={cn(
                      "cursor-pointer transition-colors hover:bg-accent/50 focus-visible:bg-accent/50 focus-visible:outline-none",
                      late && "border-l-2 border-l-destructive",
                    )}
                  >
                    <TableCell className="pl-6">
                      <div className="flex items-center gap-3">
                        <span
                          aria-hidden="true"
                          className={cn(
                            "h-8 w-[3px] shrink-0 rounded-full",
                            late ? "bg-destructive" : g.can_decide ? "bg-primary" : "bg-muted-foreground/30",
                          )}
                        />
                        <div className="min-w-0">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-medium">Approve {stepLabel(g.step_id)}</span>
                            {g.can_decide ? (
                              <StatusBadge state="wait">Action required</StatusBadge>
                            ) : (
                              <Badge variant="outline" className="text-xs text-muted-foreground">Read only</Badge>
                            )}
                          </div>
                          <div className="mt-0.5 font-mono text-xs text-muted-foreground">
                            {g.gate_id}
                            {g.subject && <> · commit {g.subject.slice(0, 10)}</>}
                          </div>
                        </div>
                      </div>
                    </TableCell>
                    {!pid && (
                      <TableCell>
                        <div className="font-medium">{g.project_name}</div>
                        <div className="font-mono text-xs text-muted-foreground">{g.project_id}</div>
                      </TableCell>
                    )}
                    <TableCell>
                      <div className="font-mono text-xs font-medium">{g.run_id}</div>
                      {g.pipeline && <div className="text-xs text-muted-foreground">{g.pipeline}</div>}
                    </TableCell>
                    <TableCell>
                      <Badge variant="secondary" className="font-mono text-xs">{g.role ?? "any role"}</Badge>
                    </TableCell>
                    <TableCell>
                      {g.checks.length === 0 ? (
                        <span className="text-xs text-muted-foreground">—</span>
                      ) : failed > 0 ? (
                        <StatusBadge state="bad">
                          <ShieldAlert className="size-3" /> {failed} failed / {g.checks.length}
                        </StatusBadge>
                      ) : (
                        <StatusBadge state="ok">{passed}/{g.checks.length} passed</StatusBadge>
                      )}
                    </TableCell>
                    <TableCell>
                      {due ? (
                        <span className={cn("inline-flex items-center gap-1 text-xs", late ? "font-medium text-destructive" : "text-muted-foreground")}>
                          <Clock className="size-3.5" /> {due}
                        </span>
                      ) : (
                        <span className="font-mono text-xs text-muted-foreground">{g.requested_at.slice(0, 16).replace("T", " ")}</span>
                      )}
                    </TableCell>
                    <TableCell className="text-right font-mono text-xs tabular-nums">
                      {money(g.cost_usd)}
                    </TableCell>
                    <TableCell className="pr-6 text-right">
                      <Button
                        type="button"
                        size="sm"
                        variant={g.can_decide ? "default" : "outline"}
                        onClick={(e) => {
                          e.stopPropagation();
                          openDecision(g);
                        }}
                      >
                        {g.can_decide ? "Decide" : "Inspect"} <ArrowRight className="size-3.5" />
                      </Button>
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </TableCard>
      )}
    </Page>
  );
}

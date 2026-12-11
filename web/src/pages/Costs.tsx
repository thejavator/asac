import { useQuery } from "@tanstack/react-query";
import { AlertCircle, Info } from "lucide-react";
import { useState } from "react";
import { api, unwrap } from "../api/client";
import { Badge } from "@/components/ui/badge";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { Crumbs, Empty, ErrorAlert, Notice, Page, PageHeader, TableCard } from "../components/app/Page";
import { Link } from "../components/Link";
import { tokens, usd } from "./overviewView";

type WindowOpt = "7d" | "30d" | "90d" | "all";

function StatCard({ label, value, hint, warn }: { label: string; value: React.ReactNode; hint?: string; warn?: boolean }) {
  return (
    <Card className={`gap-1 rounded-2xl py-4 ${warn ? "border-warning/60 bg-warning/[0.04]" : ""}`}>
      <CardHeader className="px-4">
        <CardDescription className="text-[13px]">{label}</CardDescription>
        <CardTitle className={`text-3xl font-medium tracking-tight tabular-nums ${warn ? "text-warning" : ""}`}>{value}</CardTitle>
      </CardHeader>
      {hint && <CardContent className="px-4 text-xs text-muted-foreground">{hint}</CardContent>}
    </Card>
  );
}

export function CostsPage({ go }: { go: (to: string) => void }) {
  const [windowOpt, setWindowOpt] = useState<WindowOpt>("30d");
  const q = useQuery({
    queryKey: ["costs", windowOpt],
    queryFn: () => unwrap(api.GET("/costs", { params: { query: { window: windowOpt } } })),
    refetchInterval: 30_000,
  });
  const data = q.data;
  const maxDay = data ? Math.max(...data.by_day.map((d) => d.cost_usd), 0.0001) : 1;
  const maxProj = data ? Math.max(...data.by_project.map((p) => p.cost_usd), 0.0001) : 1;

  return (
    <Page wide>
      <Crumbs go={go} items={[{ label: "Projects", to: "/" }, { label: "Costs & Budgets" }]} />
      <PageHeader
        title="Costs & Budgets"
        description="FinOps view across every project you can see. Unmeasured runs are always tracked separately and never counted as $0."
        badge={
          data && (
            <Tooltip>
              <TooltipTrigger asChild>
                <Badge
                  variant="outline"
                  className={
                    data.assurance === "verified"
                      ? "border-success/25 bg-success/12 text-success"
                      : "text-muted-foreground"
                  }
                >
                  <Info aria-hidden="true" />
                  {data.assurance === "verified" ? "Verified" : "Declared"}
                </Badge>
              </TooltipTrigger>
              <TooltipContent className="max-w-xs">
                {data.assurance === "verified"
                  ? "Figures computed centrally from verified proxy/verifier records."
                  : "Figures reported by each run's audit. They show activity and declared spend across your scope."}
              </TooltipContent>
            </Tooltip>
          )
        }
        actions={
          <Select value={windowOpt} onValueChange={(v) => setWindowOpt(v as WindowOpt)}>
            <SelectTrigger aria-label="Time window" className="w-40">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              <SelectItem value="7d">Last 7 days</SelectItem>
              <SelectItem value="30d">Last 30 days</SelectItem>
              <SelectItem value="90d">Last 90 days</SelectItem>
              <SelectItem value="all">All time</SelectItem>
            </SelectContent>
          </Select>
        }
      />

      {q.isError && <ErrorAlert title="Could not load FinOps figures">{q.error.message}</ErrorAlert>}
      {q.isPending && <Skeleton className="h-72" />}

      {data && (
        <>
          <section aria-label="FinOps totals" className="grid grid-cols-2 gap-4 lg:grid-cols-4">
            <StatCard
              label="Total spend"
              value={usd(data.total_cost_usd)}
              hint={`${tokens(data.total_tokens)} tokens across visible projects`}
            />
            <StatCard
              label="Runs"
              value={data.total_runs}
              hint={`${data.completed_runs} completed · ${data.active_runs} active · ${data.failed_runs} blocked/failed`}
            />
            <StatCard
              label="Average cost / run"
              value={data.avg_cost_per_run != null ? usd(data.avg_cost_per_run) : "—"}
              hint="Measured runs only"
            />
            <StatCard
              label="Unmeasured cost"
              value={
                <span className="inline-flex items-center gap-1.5">
                  {data.cost_unknown_runs > 0 && <AlertCircle className="size-5 text-warning" aria-hidden="true" />}
                  {data.cost_unknown_runs} run{data.cost_unknown_runs === 1 ? "" : "s"}
                </span>
              }
              hint="Never counted as $0"
              warn={data.cost_unknown_runs > 0}
            />
          </section>

          <div className="grid gap-4 lg:grid-cols-[minmax(0,1.4fr)_minmax(0,1fr)]">
            <Card>
              <CardHeader>
                <CardTitle className="text-base">Daily spend</CardTitle>
                <CardDescription>Spend grouped by run creation date.</CardDescription>
              </CardHeader>
              <CardContent>
                {data.by_day.length === 0 ? (
                  <Empty>No runs recorded in this time window.</Empty>
                ) : (
                  <div className="grid gap-3">
                    <div className="flex h-44 items-end gap-2 overflow-x-auto rounded-lg border bg-muted/20 p-4">
                      {data.by_day.map((d) => {
                        const pct = Math.max(6, Math.round((d.cost_usd / maxDay) * 100));
                        return (
                          <Tooltip key={d.date}>
                            <TooltipTrigger asChild>
                              <div className="flex min-w-8 flex-1 flex-col items-center gap-1.5">
                                <div className="flex h-32 w-full items-end justify-center">
                                  <div
                                    className="w-full max-w-10 rounded-t bg-foreground/85 transition-opacity hover:opacity-80"
                                    style={{ height: `${pct}%` }}
                                    aria-label={`${d.date}: ${usd(d.cost_usd)} (${d.runs} runs)`}
                                  />
                                </div>
                                <span className="font-mono text-[10px] text-muted-foreground">{d.date.slice(5)}</span>
                              </div>
                            </TooltipTrigger>
                            <TooltipContent>
                              <div className="font-mono text-xs">{d.date}</div>
                              <div className="text-xs font-medium">{usd(d.cost_usd)} · {d.runs} run{d.runs === 1 ? "" : "s"}</div>
                            </TooltipContent>
                          </Tooltip>
                        );
                      })}
                    </div>
                  </div>
                )}
              </CardContent>
            </Card>

            <Card>
              <CardHeader>
                <CardTitle className="text-base">By project</CardTitle>
                <CardDescription>Share of spend across projects in your scope.</CardDescription>
              </CardHeader>
              <CardContent className="grid gap-4">
                {data.by_project.length === 0 ? (
                  <Empty>No projects visible.</Empty>
                ) : (
                  data.by_project.map((p) => {
                    const pct = data.total_cost_usd > 0 ? Math.round((p.cost_usd / maxProj) * 100) : 0;
                    return (
                      <div key={p.project_id} className="grid gap-1.5">
                        <div className="flex items-baseline justify-between gap-2 text-sm">
                          <Link to={`/p/${p.project_id}/runs`} go={go} className="truncate font-medium underline-offset-4 hover:underline">
                            {p.name}
                          </Link>
                          <span className="shrink-0 font-mono text-xs tabular-nums">
                            {p.unavailable ? "Unavailable" : usd(p.cost_usd)}
                          </span>
                        </div>
                        <Progress value={p.unavailable ? 0 : pct} className="h-1.5" />
                        <div className="flex items-center justify-between text-[11px] text-muted-foreground">
                          <span>{p.runs} run{p.runs === 1 ? "" : "s"} · {tokens(p.tokens)} tokens</span>
                          {p.cost_unknown_runs > 0 && (
                            <span className="text-warning">{p.cost_unknown_runs} unmeasured</span>
                          )}
                        </div>
                      </div>
                    );
                  })
                )}
              </CardContent>
            </Card>
          </div>

          <TableCard title="By workflow" description="Cost and run counts grouped by pipeline name.">
            {data.by_workflow.length === 0 ? (
              <div className="p-6"><Empty>No workflow executions in this time window.</Empty></div>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">Workflow</TableHead>
                    <TableHead className="text-right">Runs</TableHead>
                    <TableHead className="text-right">Cost</TableHead>
                    <TableHead className="text-right">Avg / measured run</TableHead>
                    <TableHead className="pr-6 text-right">Unmeasured</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {data.by_workflow.map((w) => (
                    <TableRow key={w.pipeline}>
                      <TableCell className="pl-6 font-mono text-xs font-medium">{w.pipeline}</TableCell>
                      <TableCell className="text-right tabular-nums">{w.runs}</TableCell>
                      <TableCell className="text-right font-mono text-xs tabular-nums">{usd(w.cost_usd)}</TableCell>
                      <TableCell className="text-right font-mono text-xs tabular-nums">
                        {w.avg_cost_usd != null ? usd(w.avg_cost_usd) : "—"}
                      </TableCell>
                      <TableCell className="pr-6 text-right tabular-nums">
                        {w.cost_unknown_runs > 0 ? (
                          <span className="text-warning">{w.cost_unknown_runs}</span>
                        ) : (
                          <span className="text-muted-foreground">0</span>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </TableCard>

          <Notice title="Read-only FinOps scope">
            Managers see aggregates and spend across their visible projects without accessing code diffs.
            Governance ceilings and project budgets can be reviewed in{" "}
            <Link to="/admin" go={go} className="font-medium underline underline-offset-4">Administration</Link>.
          </Notice>
        </>
      )}
    </Page>
  );
}

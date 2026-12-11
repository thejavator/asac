import { useQuery } from "@tanstack/react-query";
import { GitBranch, LayoutGrid, List, Play, Search, Settings2, TriangleAlert } from "lucide-react";
import { useMemo, useState } from "react";
import { api, unwrap, type Schema } from "../api/client";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Empty, ErrorAlert, Page, PageHeader, TableCard } from "../components/app/Page";
import { Link } from "../components/Link";
import { OnboardWizard } from "../components/OnboardWizard";
import { StatusBadge } from "../components/StatusBadge";
import { usd } from "./overviewView";

type ViewMode = "grid" | "table";
type Project = Schema["ProjectOut"];

function connectionBadge(p: Project) {
  if (p.error) return <StatusBadge state="bad">Unavailable</StatusBadge>;
  if (p.forge_kind) return <StatusBadge state="ok">Connected · {p.forge_kind}</StatusBadge>;
  return <StatusBadge state="idle">Local</StatusBadge>;
}

export function ProjectsPage({ isAdmin, go }: { isAdmin?: boolean; go: (to: string) => void }) {
  const q = useQuery({ queryKey: ["projects"], queryFn: () => unwrap(api.GET("/projects")) });
  const [view, setView] = useState<ViewMode>("grid");
  const [search, setSearch] = useState("");

  const filtered = useMemo(() => {
    const items = q.data ?? [];
    const term = search.trim().toLowerCase();
    if (!term) return items;
    return items.filter(
      (p) =>
        p.name.toLowerCase().includes(term) ||
        p.id.toLowerCase().includes(term) ||
        (p.team ?? "").toLowerCase().includes(term) ||
        (p.forge_repo ?? p.repo ?? "").toLowerCase().includes(term),
    );
  }, [q.data, search]);

  return (
    <Page wide>
      <PageHeader
        title="Projects"
        description="Repositories connected to this workspace, with live run activity, pending gates and spend."
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <div className="relative">
              <Search className="pointer-events-none absolute top-1/2 left-2.5 size-4 -translate-y-1/2 text-muted-foreground" />
              <Input
                type="search"
                value={search}
                onChange={(e) => setSearch(e.target.value)}
                placeholder="Filter projects…"
                aria-label="Filter projects"
                className="h-9 w-52 pl-8"
              />
            </div>
            <div className="inline-flex rounded-md border bg-card p-0.5" role="group" aria-label="View mode">
              <Button
                type="button"
                size="sm"
                variant={view === "grid" ? "secondary" : "ghost"}
                className="h-8 px-2.5"
                aria-pressed={view === "grid"}
                onClick={() => setView("grid")}
              >
                <LayoutGrid className="size-4" /> Grid
              </Button>
              <Button
                type="button"
                size="sm"
                variant={view === "table" ? "secondary" : "ghost"}
                className="h-8 px-2.5"
                aria-pressed={view === "table"}
                onClick={() => setView("table")}
              >
                <List className="size-4" /> Table
              </Button>
            </div>
            {isAdmin && <OnboardWizard go={go} />}
          </div>
        }
      />

      {q.isError && <ErrorAlert title="Could not load projects">{q.error.message}</ErrorAlert>}
      {q.isPending && (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {[0, 1, 2].map((i) => <Skeleton key={i} className="h-52" />)}
        </div>
      )}
      {q.data && q.data.length === 0 && (
        <Empty>You have no access to any project yet. Ask an organisation admin to add you.</Empty>
      )}
      {q.data && q.data.length > 0 && filtered.length === 0 && (
        <Empty>No project matches “{search}”.</Empty>
      )}

      {filtered.length > 0 && view === "grid" && (
        <div className="grid gap-4 md:grid-cols-2 xl:grid-cols-3">
          {filtered.map((p) => {
            const repoLabel = p.forge_repo || p.repo;
            return (
              <Card key={p.id} className="flex flex-col justify-between gap-4 transition-shadow hover:shadow-sm">
                <CardHeader className="pb-0">
                  <div className="flex items-start justify-between gap-2">
                    <div className="min-w-0">
                      <CardTitle className="truncate text-base">
                        <Link to={`/p/${p.id}/runs`} go={go} className="underline-offset-4 hover:underline">
                          {p.name}
                        </Link>
                      </CardTitle>
                      <CardDescription className="mt-1 flex flex-wrap items-center gap-1.5 font-mono text-xs">
                        {repoLabel ? (
                          <span className="inline-flex items-center gap-1 truncate">
                            <GitBranch className="size-3 shrink-0" />
                            <span className="truncate">{repoLabel}</span>
                          </span>
                        ) : (
                          <span>{p.id}</span>
                        )}
                        {p.team && <span className="font-sans text-muted-foreground">· {p.team}</span>}
                      </CardDescription>
                    </div>
                    {connectionBadge(p)}
                  </div>
                </CardHeader>

                <CardContent className="grid gap-3 py-0">
                  <dl className="grid grid-cols-3 divide-x rounded-lg border bg-muted/20 py-2.5 text-center">
                    <div className="px-2">
                      <dd className="text-lg font-semibold tabular-nums">{p.active_runs}</dd>
                      <dt className="text-xs text-muted-foreground">Active</dt>
                    </div>
                    <div className="px-2">
                      <dd className="text-lg font-semibold tabular-nums">
                        {p.my_pending_gates > 0 ? (
                          <span className="text-warning">{p.my_pending_gates}</span>
                        ) : (
                          p.pending_gates
                        )}
                      </dd>
                      <dt className="text-xs text-muted-foreground">
                        {p.my_pending_gates > 0 ? "For you" : "Gates"}
                      </dt>
                    </div>
                    <div className="px-2">
                      <dd className="text-lg font-semibold tabular-nums">{usd(p.cost_usd ?? 0)}</dd>
                      <dt className="text-xs text-muted-foreground">
                        {(p.cost_unknown_runs ?? 0) > 0 ? `+${p.cost_unknown_runs} unmeas.` : "Spend"}
                      </dt>
                    </div>
                  </dl>

                  <div className="flex flex-wrap items-center gap-1.5">
                    {p.problem_runs > 0 && (
                      <StatusBadge state="bad">
                        <TriangleAlert className="size-3" /> {p.problem_runs} problem{p.problem_runs > 1 ? "s" : ""}
                      </StatusBadge>
                    )}
                    {(p.roles.length > 0 ? p.roles : ["reader"]).map((role) => (
                      <Badge key={role} variant="outline" className="font-mono text-[11px] text-muted-foreground">
                        {role}
                      </Badge>
                    ))}
                  </div>
                </CardContent>

                <CardFooter className="flex flex-wrap items-center gap-2 border-t pt-3">
                  <Button size="sm" onClick={() => go(`/p/${p.id}/runs`)}>
                    <Play className="size-3.5" /> Runs
                  </Button>
                  <Button size="sm" variant="outline" onClick={() => go(`/p/${p.id}/settings`)}>
                    <Settings2 className="size-3.5" /> Config
                  </Button>
                  {p.my_pending_gates > 0 && (
                    <Button size="sm" variant="ghost" className="ml-auto text-warning" onClick={() => go(`/p/${p.id}/decisions`)}>
                      {p.my_pending_gates} decision{p.my_pending_gates > 1 ? "s" : ""}
                    </Button>
                  )}
                </CardFooter>
              </Card>
            );
          })}
        </div>
      )}

      {filtered.length > 0 && view === "table" && (
        <TableCard>
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="pl-6">Project</TableHead>
                <TableHead>Connection</TableHead>
                <TableHead>Your roles</TableHead>
                <TableHead className="text-right">Active</TableHead>
                <TableHead className="text-right">Problems</TableHead>
                <TableHead className="text-right">Waiting for you</TableHead>
                <TableHead className="text-right">Spend</TableHead>
                <TableHead className="pr-6 text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {filtered.map((p) => (
                <TableRow key={p.id}>
                  <TableCell className="pl-6">
                    <div className="font-medium">
                      <Link to={`/p/${p.id}/runs`} go={go} className="underline-offset-4 hover:underline">
                        {p.name}
                      </Link>
                    </div>
                    <div className="font-mono text-xs text-muted-foreground">
                      {p.forge_repo || p.repo || p.id}
                      {p.team && <span className="font-sans"> · {p.team}</span>}
                    </div>
                  </TableCell>
                  <TableCell>{connectionBadge(p)}</TableCell>
                  <TableCell className="font-mono text-xs">{p.roles.join(", ") || "reader"}</TableCell>
                  <TableCell className="text-right tabular-nums">{p.active_runs}</TableCell>
                  <TableCell className="text-right">
                    {p.problem_runs > 0 ? <StatusBadge state="bad">{p.problem_runs}</StatusBadge> : <span className="tabular-nums text-muted-foreground">0</span>}
                  </TableCell>
                  <TableCell className="text-right">
                    {p.my_pending_gates > 0 ? <StatusBadge state="wait">{p.my_pending_gates}</StatusBadge> : <span className="tabular-nums text-muted-foreground">0</span>}
                  </TableCell>
                  <TableCell className="text-right font-mono text-xs tabular-nums">{usd(p.cost_usd ?? 0)}</TableCell>
                  <TableCell className="pr-6 text-right whitespace-nowrap">
                    <Button size="sm" variant="outline" onClick={() => go(`/p/${p.id}/settings`)}>Config</Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </TableCard>
      )}
    </Page>
  );
}

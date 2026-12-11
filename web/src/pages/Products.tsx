import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Download, GitMerge, Layers, Lock, Plus, RefreshCw } from "lucide-react";
import { useState } from "react";
import { api, csrfHeader, unwrap } from "../api/client";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Textarea } from "@/components/ui/textarea";
import { Field } from "../components/app/Form";
import { Crumbs, Empty, ErrorAlert, Page, PageHeader } from "../components/app/Page";
import { StatusBadge } from "../components/StatusBadge";

export function ProductsPage({ isAdmin, go }: { isAdmin: boolean; go: (to: string) => void }) {
  const qc = useQueryClient();
  const productsQ = useQuery({ queryKey: ["products"], queryFn: () => unwrap(api.GET("/products")) });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const activeId = selectedId ?? productsQ.data?.[0]?.id ?? null;

  const initsQ = useQuery({
    enabled: Boolean(activeId),
    queryKey: ["initiatives", activeId],
    queryFn: () => unwrap(api.GET("/products/{product_id}/initiatives", { params: { path: { product_id: activeId! } } })),
  });

  const [newInitOpen, setNewInitOpen] = useState(false);
  const [initTitle, setInitTitle] = useState("");
  const [initReq, setInitReq] = useState("");

  const createInit = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/products/{product_id}/initiatives", {
          params: { path: { product_id: activeId! } },
          body: { title: initTitle, request: initReq, contract: "" },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      setNewInitOpen(false);
      setInitTitle("");
      setInitReq("");
      void qc.invalidateQueries({ queryKey: ["initiatives", activeId] });
    },
  });

  const reconcile = useMutation({
    mutationFn: (initId: string) =>
      unwrap(
        api.POST("/products/{product_id}/initiatives/{init_id}/reconcile", {
          params: { path: { product_id: activeId!, init_id: initId } },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["initiatives", activeId] }),
  });

  const products = productsQ.data ?? [];
  const active = products.find((p) => p.id === activeId);

  return (
    <Page wide>
      <Crumbs go={go} items={[{ label: "Projects", to: "/" }, { label: "Products & Initiatives" }]} />
      <PageHeader
        title="Products & Multi-Repo Initiatives (L5)"
        description="Coordinate cross-repository waves, shared contracts, and merge_after locks across back-end and front-end repositories."
        badge={<Badge variant="secondary" className="gap-1"><Layers className="size-3" /> {products.length} products</Badge>}
      />

      {productsQ.isError && <ErrorAlert title="Could not load products">{productsQ.error.message}</ErrorAlert>}
      {productsQ.isPending && <Skeleton className="h-48" />}
      {productsQ.data && products.length === 0 && (
        <Empty>
          No multi-repo Product configured yet. {isAdmin ? "Create one via POST /api/v1/products to orchestrate cross-repo initiatives." : "Ask an Admin to define a Product."}
        </Empty>
      )}

      {products.length > 0 && (
        <div className="grid gap-6 lg:grid-cols-[18rem_minmax(0,1fr)]">
          <div className="grid gap-2 self-start">
            {products.map((p) => (
              <button
                key={p.id}
                type="button"
                onClick={() => setSelectedId(p.id)}
                className={`grid gap-1 rounded-xl border p-3.5 text-left transition-all ${
                  p.id === activeId ? "border-primary bg-primary/[0.05] ring-2 ring-primary/15" : "border-border bg-card hover:border-input"
                }`}
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-medium">{p.name}</span>
                  <Badge variant="outline" className="font-mono text-[10px]">{p.repos.length} repos</Badge>
                </div>
                <span className="font-mono text-xs text-muted-foreground">{p.id}</span>
              </button>
            ))}
          </div>

          {active && (
            <div className="grid gap-6">
              <Card className="rounded-2xl">
                <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3">
                  <div>
                    <CardTitle>{active.name}</CardTitle>
                    <CardDescription>{active.description || "Multi-repository product topology"}</CardDescription>
                  </div>
                  <div className="flex flex-wrap gap-2">
                    <Button asChild size="sm" variant="outline">
                      <a href={`/api/v1/products/${encodeURIComponent(active.id)}/export.yaml`} download={`${active.id}.product.yaml`}>
                        <Download className="size-3.5" /> Export YAML
                      </a>
                    </Button>
                    <Dialog open={newInitOpen} onOpenChange={setNewInitOpen}>
                      <DialogTrigger asChild>
                        <Button size="sm" className="shadow-sm shadow-primary/25">
                          <Plus className="size-3.5" /> New Initiative
                        </Button>
                      </DialogTrigger>
                      <DialogContent>
                        <DialogHeader>
                          <DialogTitle>Launch Multi-Repo Initiative</DialogTitle>
                          <DialogDescription>Spawns wave-ordered child runs across all repositories in {active.name}.</DialogDescription>
                        </DialogHeader>
                        <form className="grid gap-4" onSubmit={(e) => { e.preventDefault(); createInit.mutate(); }}>
                          <Field id="in-title" label="Initiative title">
                            <Input id="in-title" required value={initTitle} onChange={(e) => setInitTitle(e.target.value)} placeholder="Add VAT v2 across API + Web" />
                          </Field>
                          <Field id="in-req" label="Shared request & contract">
                            <Textarea id="in-req" required rows={4} value={initReq} onChange={(e) => setInitReq(e.target.value)} />
                          </Field>
                          {createInit.error && <ErrorAlert title="Could not create initiative">{createInit.error.message}</ErrorAlert>}
                          <DialogFooter>
                            <Button type="button" variant="outline" onClick={() => setNewInitOpen(false)}>Cancel</Button>
                            <Button type="submit" disabled={createInit.isPending}>Launch Initiative</Button>
                          </DialogFooter>
                        </form>
                      </DialogContent>
                    </Dialog>
                  </div>
                </CardHeader>
                <CardContent className="grid gap-2">
                  {active.repos.map((r) => (
                    <div key={r.project_id} className="flex flex-wrap items-center gap-2 rounded-xl border bg-sidebar px-3.5 py-2.5 text-sm">
                      <Badge variant="secondary" className="font-mono text-xs">Wave {active.waves[r.project_id] ?? 0}</Badge>
                      <span className="font-mono font-medium">{r.project_id}</span>
                      {(r.publishes ?? []).length > 0 && (
                        <Badge variant="outline" className="font-mono text-xs">publishes: {(r.publishes ?? []).join(", ")}</Badge>
                      )}
                      {(r.merge_after ?? []).length > 0 && (
                        <Badge variant="outline" className="gap-1 font-mono text-xs">
                          <Lock className="size-3" /> merge_after: {(r.merge_after ?? []).join(", ")}
                        </Badge>
                      )}
                    </div>
                  ))}
                </CardContent>
              </Card>

              <div className="grid gap-4">
                <h2 className="text-base font-medium">Initiatives</h2>
                {initsQ.isPending && <Skeleton className="h-32" />}
                {initsQ.data && initsQ.data.length === 0 && <Empty>No multi-repo initiatives yet.</Empty>}
                {(initsQ.data ?? []).map((init) => (
                  <Card key={init.initiative_id} className="rounded-2xl">
                    <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-2 pb-3">
                      <div>
                        <div className="flex items-center gap-2">
                          <StatusBadge state={init.status === "completed" ? "ok" : init.status === "drifted" ? "bad" : "wait"}>
                            {init.status}
                          </StatusBadge>
                          <span className="font-mono text-xs text-muted-foreground">{init.initiative_id}</span>
                        </div>
                        <CardTitle className="mt-1 text-base">{init.title}</CardTitle>
                        <CardDescription className="font-mono text-xs">
                          contract {init.contract_digest.slice(0, 18)}… · by {init.created_by}
                        </CardDescription>
                      </div>
                      {init.status === "drifted" && (
                        <Button size="sm" variant="outline" disabled={reconcile.isPending} onClick={() => reconcile.mutate(init.initiative_id)}>
                          <RefreshCw className="size-3.5" /> Reconcile drifted children
                        </Button>
                      )}
                    </CardHeader>
                    <CardContent className="grid gap-2">
                      {init.children.map((c) => (
                        <div key={c.project_id} className="flex flex-wrap items-center gap-2 rounded-xl border px-3.5 py-2.5 text-sm">
                          <Badge variant="secondary" className="font-mono text-xs">W{c.wave}</Badge>
                          <span className="font-mono font-medium">{c.project_id}</span>
                          <StatusBadge state={c.status === "merged" ? "ok" : c.status === "drifted" ? "bad" : "wait"}>
                            {c.status}
                          </StatusBadge>
                          <span className="font-mono text-xs text-muted-foreground">{c.run_id}</span>
                          {(c.merge_blockers ?? []).length > 0 && (
                            <span className="ml-auto flex items-center gap-1 text-xs text-warning">
                              <Lock className="size-3" /> {c.merge_blockers?.[0]}
                            </span>
                          )}
                          {c.can_merge && (
                            <Badge variant="outline" className="ml-auto gap-1 border-success/40 text-success">
                              <GitMerge className="size-3" /> Ready to merge
                            </Badge>
                          )}
                        </div>
                      ))}
                    </CardContent>
                  </Card>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </Page>
  );
}

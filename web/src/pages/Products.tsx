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
  const projectsQ = useQuery({ queryKey: ["projects"], queryFn: () => unwrap(api.GET("/projects")) });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const activeId = selectedId ?? productsQ.data?.[0]?.id ?? null;

  const [newProdOpen, setNewProdOpen] = useState(false);
  const [prodId, setProdId] = useState("");
  const [prodName, setProdName] = useState("");
  const [prodDesc, setProdDesc] = useState("");
  const [prodRepos, setProdRepos] = useState<Array<{ project_id: string; publishes: string; merge_after: string }>>([
    { project_id: "", publishes: "", merge_after: "" },
  ]);

  const createProduct = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/products", {
          body: {
            id: prodId.trim(),
            name: prodName.trim(),
            description: prodDesc.trim(),
            repos: prodRepos
              .filter((r) => r.project_id.trim())
              .map((r) => ({
                project_id: r.project_id.trim(),
                publishes: r.publishes.split(",").map((s) => s.trim()).filter(Boolean),
                consumes: [],
                merge_after: r.merge_after.split(",").map((s) => s.trim()).filter(Boolean),
              })),
            source_mode: "portal",
          },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: (created) => {
      setNewProdOpen(false);
      setProdId("");
      setProdName("");
      setProdDesc("");
      setProdRepos([{ project_id: "", publishes: "", merge_after: "" }]);
      setSelectedId(created.id);
      void qc.invalidateQueries({ queryKey: ["products"] });
    },
  });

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
        actions={
          isAdmin ? (
            <Dialog open={newProdOpen} onOpenChange={setNewProdOpen}>
              <DialogTrigger asChild>
                <Button size="sm" className="shadow-sm shadow-primary/25">
                  <Plus className="size-3.5" /> New Product
                </Button>
              </DialogTrigger>
              <DialogContent className="max-w-xl">
                <DialogHeader>
                  <DialogTitle>Create Multi-Repo Product (L5)</DialogTitle>
                  <DialogDescription>
                    Group repositories into wave-ordered dependencies with shared contracts and merge_after locks.
                  </DialogDescription>
                </DialogHeader>
                <form className="grid gap-4" onSubmit={(e) => { e.preventDefault(); createProduct.mutate(); }}>
                  <div className="grid gap-3 sm:grid-cols-2">
                    <Field id="pr-id" label="Product ID">
                      <Input id="pr-id" required pattern="[a-z][a-z0-9\-]{0,40}" className="font-mono" placeholder="checkout-suite" value={prodId} onChange={(e) => setProdId(e.target.value)} />
                    </Field>
                    <Field id="pr-name" label="Display name">
                      <Input id="pr-name" required placeholder="Checkout Suite" value={prodName} onChange={(e) => setProdName(e.target.value)} />
                    </Field>
                  </div>
                  <Field id="pr-desc" label="Description (optional)">
                    <Input id="pr-desc" placeholder="Billing API + Web Front-end" value={prodDesc} onChange={(e) => setProdDesc(e.target.value)} />
                  </Field>
                  <div className="grid gap-2">
                    <div className="flex items-center justify-between">
                      <span className="text-xs font-medium">Repositories & wave dependencies</span>
                      <Button
                        type="button"
                        variant="outline"
                        size="sm"
                        className="h-7 text-xs"
                        onClick={() => setProdRepos([...prodRepos, { project_id: "", publishes: "", merge_after: "" }])}
                      >
                        <Plus className="size-3" /> Add repo
                      </Button>
                    </div>
                    {prodRepos.map((row, idx) => (
                      <div key={idx} className="grid gap-2 rounded-lg border bg-muted/20 p-2.5 sm:grid-cols-3">
                        <select
                          required
                          className="h-8 rounded-md border border-input bg-background px-2 font-mono text-xs"
                          value={row.project_id}
                          onChange={(e) => setProdRepos(prodRepos.map((r, i) => (i === idx ? { ...r, project_id: e.target.value } : r)))}
                        >
                          <option value="">Select project…</option>
                          {(projectsQ.data ?? []).map((p) => (
                            <option key={p.id} value={p.id}>{p.id}</option>
                          ))}
                        </select>
                        <Input
                          className="h-8 font-mono text-xs"
                          placeholder="publishes (e.g. openapi)"
                          value={row.publishes}
                          onChange={(e) => setProdRepos(prodRepos.map((r, i) => (i === idx ? { ...r, publishes: e.target.value } : r)))}
                        />
                        <Input
                          className="h-8 font-mono text-xs"
                          placeholder="merge_after (project ids)"
                          value={row.merge_after}
                          onChange={(e) => setProdRepos(prodRepos.map((r, i) => (i === idx ? { ...r, merge_after: e.target.value } : r)))}
                        />
                      </div>
                    ))}
                  </div>
                  {createProduct.error && <ErrorAlert title="Could not create product">{createProduct.error.message}</ErrorAlert>}
                  <DialogFooter>
                    <Button type="button" variant="outline" onClick={() => setNewProdOpen(false)}>Cancel</Button>
                    <Button type="submit" disabled={createProduct.isPending}>Create Product</Button>
                  </DialogFooter>
                </form>
              </DialogContent>
            </Dialog>
          ) : undefined
        }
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

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Check, MessageSquarePlus, Play, Send, Share2, Sparkles } from "lucide-react";
import { useState } from "react";
import { api, csrfHeader, unwrap } from "../api/client";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { cn } from "@/lib/utils";
import { Field } from "../components/app/Form";
import { Crumbs, Empty, ErrorAlert, Page, PageHeader } from "../components/app/Page";
import { Markdown } from "../components/Markdown";
import { StatusBadge } from "../components/StatusBadge";

function specTone(status: string): "ok" | "wait" | "idle" {
  if (status === "ready" || status === "in_run") return "ok";
  if (status === "needs_dev" || status === "grilling") return "wait";
  return "idle";
}

export function SpecStudioPage({ pid, specId, go }: { pid: string; specId?: string; go: (to: string) => void }) {
  const qc = useQueryClient();
  const listQ = useQuery({
    queryKey: ["specs", pid],
    queryFn: () => unwrap(api.GET("/projects/{pid}/specs", { params: { path: { pid } } })),
  });
  const detailQ = useQuery({
    enabled: Boolean(specId),
    queryKey: ["spec", pid, specId],
    queryFn: () => unwrap(api.GET("/projects/{pid}/specs/{spec_id}", { params: { path: { pid, spec_id: specId! } } })),
  });
  const cfgQ = useQuery({
    queryKey: ["project-config", pid],
    queryFn: () => unwrap(api.GET("/projects/{pid}/config", { params: { path: { pid } } })),
  });

  const [newOpen, setNewOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [requestText, setRequestText] = useState("");
  const [sourceRef, setSourceRef] = useState("");
  const [chatInput, setChatInput] = useState("");
  const [pipeline, setPipeline] = useState("feature");

  const create = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/projects/{pid}/specs", {
          params: { path: { pid } },
          body: {
            title,
            request: requestText,
            source_ref: sourceRef || null,
            spec_level: 3,
            active_skills: ["grill-me", "write-a-prd", "vertical-slice"],
          },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: (created) => {
      setNewOpen(false);
      setTitle("");
      setRequestText("");
      setSourceRef("");
      void qc.invalidateQueries({ queryKey: ["specs", pid] });
      go(`/p/${pid}/specs/${created.session.spec_id}`);
    },
  });

  const postMsg = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/projects/{pid}/specs/{spec_id}/messages", {
          params: { path: { pid, spec_id: specId! } },
          body: { content: chatInput },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      setChatInput("");
      void qc.invalidateQueries({ queryKey: ["spec", pid, specId] });
      void qc.invalidateQueries({ queryKey: ["specs", pid] });
    },
  });

  const regrill = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/projects/{pid}/specs/{spec_id}/grill", {
          params: { path: { pid, spec_id: specId! } },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["spec", pid, specId] });
      void qc.invalidateQueries({ queryKey: ["specs", pid] });
    },
  });

  const resolveQ = useMutation({
    mutationFn: ({ qid, decision }: { qid: string; decision: string }) =>
      unwrap(
        api.POST("/projects/{pid}/specs/{spec_id}/questions/{qid}/resolve", {
          params: { path: { pid, spec_id: specId!, qid } },
          body: { decision },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["spec", pid, specId] });
      void qc.invalidateQueries({ queryKey: ["specs", pid] });
    },
  });

  const escalateQ = useMutation({
    mutationFn: (qid: string) =>
      unwrap(
        api.POST("/projects/{pid}/specs/{spec_id}/questions/{qid}/escalate", {
          params: { path: { pid, spec_id: specId!, qid } },
          body: { target_role: "tech_lead" },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["spec", pid, specId] });
      void qc.invalidateQueries({ queryKey: ["specs", pid] });
    },
  });

  const launch = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/projects/{pid}/specs/{spec_id}/launch-run", {
          params: { path: { pid, spec_id: specId! } },
          body: { pipeline },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: (res) => {
      void qc.invalidateQueries({ queryKey: ["specs", pid] });
      void qc.invalidateQueries({ queryKey: ["spec", pid, specId] });
      void qc.invalidateQueries({ queryKey: ["runs", pid] });
      go(`/p/${pid}/runs/${res.run_id}`);
    },
  });

  // Catalogue view when no specId selected
  if (!specId) {
    return (
      <Page wide>
        <Crumbs go={go} items={[{ label: "Projects", to: "/" }, { label: pid, to: `/p/${pid}/runs` }, { label: "Specs & Chat" }]} />
        <PageHeader
          title="Specs & SDD Studio"
          description="Refine requests with grill-me decision trees (PO ↔ Dev) in readonly sandbox before freezing SPEC.md and launching a governed run."
          actions={
            <Dialog open={newOpen} onOpenChange={setNewOpen}>
              <DialogTrigger asChild>
                <Button size="sm" className="shadow-sm shadow-primary/25">
                  <MessageSquarePlus className="size-4" /> New SDD Spec
                </Button>
              </DialogTrigger>
              <DialogContent>
                <DialogHeader>
                  <DialogTitle className="flex items-center gap-2"><Sparkles className="size-4 text-primary" /> Start an SDD Spec Session</DialogTitle>
                  <DialogDescription>Opens Round 1 grill-me questions and drafts INTENT.md, SPEC.md, and PLAN.md.</DialogDescription>
                </DialogHeader>
                <form className="grid gap-4" onSubmit={(e) => { e.preventDefault(); create.mutate(); }}>
                  <Field id="sp-title" label="Feature / Story title">
                    <Input id="sp-title" required value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Add tiered discount calculation" />
                  </Field>
                  <Field id="sp-ref" label="Ticket reference (optional)">
                    <Input id="sp-ref" className="font-mono" value={sourceRef} onChange={(e) => setSourceRef(e.target.value)} placeholder="github:#12 or PAY-140" />
                  </Field>
                  <Field id="sp-req" label="Initial request">
                    <Textarea id="sp-req" required rows={4} value={requestText} onChange={(e) => setRequestText(e.target.value)} />
                  </Field>
                  {create.error && <ErrorAlert title="Could not create spec session">{create.error.message}</ErrorAlert>}
                  <DialogFooter>
                    <Button type="button" variant="outline" onClick={() => setNewOpen(false)}>Cancel</Button>
                    <Button type="submit" disabled={create.isPending}>Start SDD session</Button>
                  </DialogFooter>
                </form>
              </DialogContent>
            </Dialog>
          }
        />

        {listQ.isError && <ErrorAlert title="Could not load specs">{listQ.error.message}</ErrorAlert>}
        {listQ.isPending && <Skeleton className="h-48" />}
        {listQ.data && listQ.data.length === 0 && <Empty>No SDD spec session yet. Click “New SDD Spec” to start refining a request.</Empty>}
        {listQ.data && listQ.data.length > 0 && (
          <div className="grid gap-4 md:grid-cols-2">
            {listQ.data.map((s) => (
              <Card
                key={s.spec_id}
                role="button"
                tabIndex={0}
                onClick={() => go(`/p/${pid}/specs/${s.spec_id}`)}
                onKeyDown={(e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); go(`/p/${pid}/specs/${s.spec_id}`); } }}
                className="cursor-pointer rounded-2xl transition-all hover:border-input hover:shadow-sm"
              >
                <CardHeader>
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <StatusBadge state={specTone(s.status)}>{s.status}</StatusBadge>
                    <span className="font-mono text-xs text-muted-foreground">{s.spec_id}</span>
                  </div>
                  <CardTitle className="text-base">{s.title}</CardTitle>
                  <CardDescription className="flex flex-wrap gap-1.5 pt-1">
                    {s.active_skills.map((sk) => (
                      <Badge key={sk} variant="secondary" className="font-mono text-[11px]">{sk}</Badge>
                    ))}
                    <Badge variant="outline" className="font-mono text-[11px]">specLevel {s.spec_level}</Badge>
                  </CardDescription>
                </CardHeader>
                <CardContent className="flex items-center justify-between text-xs text-muted-foreground">
                  <span>by {s.created_by}</span>
                  {s.spec_sha256 ? <span className="font-mono text-success">{s.spec_sha256.slice(0, 18)}…</span> : <span>Draft</span>}
                </CardContent>
              </Card>
            ))}
          </div>
        )}
      </Page>
    );
  }

  // Split Spec Studio view
  const detail = detailQ.data;
  const session = detail?.session;
  const pipelines = cfgQ.data?.pipelines ?? ["feature"];

  return (
    <Page wide>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Crumbs
          go={go}
          items={[
            { label: "Projects", to: "/" },
            { label: pid, to: `/p/${pid}/runs` },
            { label: "Specs & Chat", to: `/p/${pid}/specs` },
            { label: specId },
          ]}
        />
        <div className="flex flex-wrap items-center gap-2">
          <Button
            variant="secondary"
            size="sm"
            disabled={regrill.isPending || postMsg.isPending}
            onClick={() => regrill.mutate()}
          >
            <Sparkles className="size-3.5 text-primary" />
            {regrill.isPending ? "Grilling repo…" : "Ask AI analyst"}
          </Button>
          <Button variant="outline" size="sm" onClick={() => go(`/p/${pid}/specs`)}>
            <ArrowLeft className="size-3.5" /> All specs
          </Button>
        </div>
      </div>

      {detailQ.isError && <ErrorAlert title="Could not load spec session">{detailQ.error.message}</ErrorAlert>}
      {regrill.error && <ErrorAlert title="AI analyst turn failed">{regrill.error.message}</ErrorAlert>}
      {detailQ.isPending && <Skeleton className="h-72" />}

      {detail && session && (
        <>
          <PageHeader
            title={session.title}
            description={`SDD Studio (readonly) · specLevel ${session.spec_level} · created by ${session.created_by}`}
            badge={
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge state={specTone(session.status)}>{session.status}</StatusBadge>
                {session.cost_usd > 0 && (
                  <Badge variant="secondary" className="font-mono text-xs">
                    ${session.cost_usd.toFixed(4)}
                  </Badge>
                )}
                {session.spec_sha256 && (
                  <Badge variant="outline" className="font-mono text-xs">{session.spec_sha256.slice(0, 18)}…</Badge>
                )}
              </div>
            }
          />

          {/* SDD Chain Bar */}
          <div className="flex flex-wrap items-center gap-2 rounded-xl border bg-sidebar px-4 py-2.5 font-mono text-xs">
            <Badge variant="secondary">Request</Badge>
            <span className="text-muted-foreground">→</span>
            <Badge variant="secondary">INTENT.md</Badge>
            <span className="text-muted-foreground">→</span>
            <Badge className={session.status === "ready" || session.status === "in_run" ? "bg-success text-success-foreground" : ""}>
              SPEC.md {session.status === "ready" || session.status === "in_run" ? "verified" : "draft"}
            </Badge>
            <span className="text-muted-foreground">→</span>
            <Badge variant="secondary">PLAN.md</Badge>
            <span className="text-muted-foreground">→</span>
            <Badge variant={session.run_id ? "default" : "outline"}>{session.run_id ?? "Run"}</Badge>
          </div>

          <div className="grid items-start gap-6 lg:grid-cols-[minmax(0,1.25fr)_minmax(0,1fr)]">
            {/* LEFT: Grill-Me Decision Cards + Chat */}
            <div className="grid gap-4">
              {detail.questions.map((q) => (
                <Card
                  key={q.question_id}
                  className={cn(
                    "rounded-2xl",
                    q.status === "resolved" && "border-success/40 bg-success/[0.03]",
                    q.status === "escalated" && "border-warning/60 bg-warning/[0.04]",
                    q.status === "open" && "border-primary/40",
                  )}
                >
                  <CardHeader className="pb-2">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <div className="flex items-center gap-2">
                        <Badge variant="secondary" className="font-mono text-xs">{q.code}</Badge>
                        <Badge variant="outline" className="font-mono text-xs">{q.owner_role}</Badge>
                      </div>
                      <StatusBadge state={q.status === "resolved" ? "ok" : q.status === "escalated" ? "wait" : "idle"}>
                        {q.status}
                      </StatusBadge>
                    </div>
                    <CardTitle className="text-sm font-medium">{q.title}</CardTitle>
                    <CardDescription>{q.body}</CardDescription>
                  </CardHeader>
                  <CardContent className="grid gap-3">
                    <div className="rounded-r-lg border-l-[3px] border-l-primary bg-primary/[0.05] px-3 py-2 text-xs">
                      <b>Recommendation:</b> {q.recommendation}
                    </div>
                    {q.decision && (
                      <div className="text-xs text-muted-foreground">
                        <b>Decision:</b> {q.decision} · signed by <span className="text-foreground">{q.decided_by}</span>
                      </div>
                    )}
                    {q.status !== "resolved" && (
                      <div className="flex flex-wrap gap-2">
                        <Button
                          type="button"
                          size="sm"
                          disabled={resolveQ.isPending}
                          onClick={() => resolveQ.mutate({ qid: q.question_id, decision: q.recommendation })}
                        >
                          <Check className="size-3.5" /> Accept recommendation
                        </Button>
                        {q.status !== "escalated" && (
                          <Button
                            type="button"
                            size="sm"
                            variant="outline"
                            disabled={escalateQ.isPending}
                            onClick={() => escalateQ.mutate(q.question_id)}
                          >
                            <Share2 className="size-3.5" /> Escalate to Dev (Inbox)
                          </Button>
                        )}
                      </div>
                    )}
                  </CardContent>
                </Card>
              ))}

              {/* Chat Thread */}
              <Card className="rounded-2xl">
                <CardHeader className="pb-3">
                  <CardTitle className="text-base">Refinement thread</CardTitle>
                </CardHeader>
                <CardContent className="grid gap-3">
                  {detail.messages.map((m) => (
                    <div key={m.seq} className="rounded-xl border bg-card p-3 text-sm">
                      <div className="mb-1 flex items-center justify-between text-xs text-muted-foreground">
                        <span className="font-medium text-foreground">{m.author}</span>
                        <span className="font-mono">{m.at}</span>
                      </div>
                      <Markdown>{m.content}</Markdown>
                    </div>
                  ))}
                  {(postMsg.isPending || regrill.isPending) && (
                    <div className="rounded-xl border border-primary/30 bg-primary/[0.04] px-3 py-2 text-xs text-primary">
                      AI analyst is inspecting the repository &amp; approved memory (readonly)…
                    </div>
                  )}
                  <form
                    className="flex items-end gap-2 pt-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      if (chatInput.trim()) postMsg.mutate();
                    }}
                  >
                    <Textarea
                      rows={2}
                      placeholder="Add clarification, edge case, or constraint…"
                      value={chatInput}
                      onChange={(e) => setChatInput(e.target.value)}
                    />
                    <Button type="submit" disabled={postMsg.isPending || regrill.isPending || !chatInput.trim()}>
                      <Send className="size-4" />
                    </Button>
                  </form>
                </CardContent>
              </Card>
            </div>

            {/* RIGHT: Live SDD Contract + Confirmed Run Launch */}
            <div className="grid gap-4">
              {session.status === "ready" && (
                <Card className="rounded-2xl border-[1.5px] border-primary bg-primary/[0.05]">
                  <CardHeader className="pb-3">
                    <span className="font-mono text-[11px] font-medium tracking-wider uppercase text-primary">
                      Spec verified & ready
                    </span>
                    <CardTitle className="text-base">Confirm & launch governed run</CardTitle>
                    <CardDescription>
                      Freezes SPEC.md ({session.spec_sha256?.slice(0, 16)}…) and starts the selected pipeline.
                    </CardDescription>
                  </CardHeader>
                  <CardContent className="grid gap-3">
                    <Field id="launch-pipe" label="Pipeline">
                      <Select value={pipeline} onValueChange={setPipeline}>
                        <SelectTrigger id="launch-pipe" className="bg-card"><SelectValue /></SelectTrigger>
                        <SelectContent>
                          {pipelines.map((p) => <SelectItem key={p} value={p}>{p}</SelectItem>)}
                        </SelectContent>
                      </Select>
                    </Field>
                    {launch.error && <ErrorAlert title="Could not launch run">{launch.error.message}</ErrorAlert>}
                    <Button
                      type="button"
                      disabled={launch.isPending}
                      className="shadow-sm shadow-primary/25"
                      onClick={() => launch.mutate()}
                    >
                      <Play className="size-4" /> {launch.isPending ? "Launching…" : "Confirm & launch run"}
                    </Button>
                  </CardContent>
                </Card>
              )}

              <Card className="rounded-2xl">
                <CardHeader className="pb-2">
                  <CardTitle className="text-base">Live SDD Contract</CardTitle>
                </CardHeader>
                <CardContent>
                  <Tabs defaultValue="spec" className="gap-3">
                    <TabsList>
                      <TabsTrigger value="spec">SPEC.md</TabsTrigger>
                      <TabsTrigger value="intent">INTENT.md</TabsTrigger>
                      <TabsTrigger value="plan">PLAN.md</TabsTrigger>
                    </TabsList>
                    <TabsContent value="spec"><Markdown>{session.spec_md}</Markdown></TabsContent>
                    <TabsContent value="intent"><Markdown>{session.intent_md}</Markdown></TabsContent>
                    <TabsContent value="plan"><Markdown>{session.plan_md}</Markdown></TabsContent>
                  </Tabs>
                </CardContent>
              </Card>
            </div>
          </div>
        </>
      )}
    </Page>
  );
}

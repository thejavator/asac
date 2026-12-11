import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft, Check, Edit3, Flame, MessageSquarePlus, Play, RotateCcw, Save, Send, Share2, Sparkles,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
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
  const params = new URLSearchParams(window.location.search);
  const fromInbox = params.get("from");
  const focusQuestionId = params.get("question");
  const inboxTarget = fromInbox === "project-inbox" ? `/p/${pid}/decisions` : "/decisions";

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
  const [pipelineOverride, setPipelineOverride] = useState<string | null>(null);
  const [replyOpenQid, setReplyOpenQid] = useState<string | null>(null);
  const [replyDraft, setReplyDraft] = useState("");
  const [editingDoc, setEditingDoc] = useState<"spec" | "intent" | "plan" | null>(null);
  const [docDraft, setDocDraft] = useState("");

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

  const [streamingText, setStreamingText] = useState("");
  const postMsg = useMutation({
    mutationFn: async (overrideText?: string) => {
      const content = overrideText ?? chatInput;
      setStreamingText("");
      // P2.9: Use SSE streaming endpoint in real browsers; fall back to JSON POST in jsdom/mocked tests.
      if (typeof window !== "undefined" && typeof fetch === "function" && typeof ReadableStream !== "undefined") {
        try {
          const resp = await fetch(
            `/api/v1/projects/${encodeURIComponent(pid)}/specs/${encodeURIComponent(specId!)}/messages/stream`,
            {
              method: "POST",
              headers: { "Content-Type": "application/json", ...csrfHeader() },
              body: JSON.stringify({ content }),
            },
          );
          if (resp.ok && resp.body && resp.headers.get("content-type")?.includes("text/event-stream")) {
            const reader = resp.body.getReader();
            const decoder = new TextDecoder();
            let buf = "";
            let finalDetail: unknown = null;
            while (true) {
              const { value, done } = await reader.read();
              if (done) break;
              buf += decoder.decode(value, { stream: true });
              const frames = buf.split("\n\n");
              buf = frames.pop() ?? "";
              for (const frame of frames) {
                const ev = frame.match(/^event:\s*(\S+)/m)?.[1];
                const rawData = frame.match(/^data:\s*(.+)$/m)?.[1];
                if (!ev || !rawData) continue;
                const parsed = JSON.parse(rawData);
                if (ev === "chunk" && typeof parsed.text === "string") {
                  setStreamingText((prev) => prev + parsed.text);
                } else if (ev === "done") {
                  finalDetail = parsed;
                }
              }
            }
            if (finalDetail) return finalDetail as never;
          }
        } catch {
          // Fall through to standard JSON POST
        }
      }
      return unwrap(
        api.POST("/projects/{pid}/specs/{spec_id}/messages", {
          params: { path: { pid, spec_id: specId! } },
          body: { content },
          headers: csrfHeader(),
        }),
      );
    },
    onSuccess: () => {
      setStreamingText("");
      setChatInput("");
      setReplyOpenQid(null);
      setReplyDraft("");
      void qc.invalidateQueries({ queryKey: ["spec", pid, specId] });
      void qc.invalidateQueries({ queryKey: ["specs", pid] });
      void qc.invalidateQueries({ queryKey: ["decisions"] });
    },
    onError: () => setStreamingText(""),
  });

  const regrill = useMutation({
    mutationFn: (mode: "grill" | "challenge") =>
      unwrap(
        api.POST("/projects/{pid}/specs/{spec_id}/grill", {
          params: { path: { pid, spec_id: specId! } },
          body: { mode },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["spec", pid, specId] });
      void qc.invalidateQueries({ queryKey: ["specs", pid] });
    },
  });

  const resolveQ = useMutation({
    mutationFn: ({ qid, decision, continueGrill }: { qid: string; decision: string; continueGrill?: boolean }) =>
      unwrap(
        api.POST("/projects/{pid}/specs/{spec_id}/questions/{qid}/resolve", {
          params: { path: { pid, spec_id: specId!, qid } },
          body: { decision, continue_grill: continueGrill ?? true },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      setReplyOpenQid(null);
      setReplyDraft("");
      void qc.invalidateQueries({ queryKey: ["spec", pid, specId] });
      void qc.invalidateQueries({ queryKey: ["specs", pid] });
      void qc.invalidateQueries({ queryKey: ["decisions"] });
    },
  });

  const reopenQ = useMutation({
    mutationFn: (qid: string) =>
      unwrap(
        api.POST("/projects/{pid}/specs/{spec_id}/questions/{qid}/reopen", {
          params: { path: { pid, spec_id: specId!, qid } },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["spec", pid, specId] });
      void qc.invalidateQueries({ queryKey: ["specs", pid] });
    },
  });

  const escalateQ = useMutation({
    mutationFn: ({ qid, targetRole }: { qid: string; targetRole: string }) =>
      unwrap(
        api.POST("/projects/{pid}/specs/{spec_id}/questions/{qid}/escalate", {
          params: { path: { pid, spec_id: specId!, qid } },
          body: { target_role: targetRole, continue_grill: true },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: ["spec", pid, specId] });
      void qc.invalidateQueries({ queryKey: ["specs", pid] });
      void qc.invalidateQueries({ queryKey: ["decisions"] });
    },
  });

  const saveDocs = useMutation({
    mutationFn: (body: { spec_md?: string; intent_md?: string; plan_md?: string }) =>
      unwrap(
        api.PUT("/projects/{pid}/specs/{spec_id}/documents", {
          params: { path: { pid, spec_id: specId! } },
          body,
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      setEditingDoc(null);
      setDocDraft("");
      void qc.invalidateQueries({ queryKey: ["spec", pid, specId] });
      void qc.invalidateQueries({ queryKey: ["specs", pid] });
    },
  });

  const pipelines = useMemo(() => cfgQ.data?.pipelines ?? ["feature"], [cfgQ.data]);
  const bootstrapCompleted = Boolean(cfgQ.data?.bootstrap_completed);
  const recommendedPipeline = useMemo(() => {
    if (pipelines.includes("bootstrap") && !bootstrapCompleted) return "bootstrap";
    if (pipelines.includes("feature")) return "feature";
    if (pipelines.includes("sdd-feature")) return "sdd-feature";
    return pipelines[0] ?? "feature";
  }, [pipelines, bootstrapCompleted]);
  const pipeline = pipelineOverride ?? recommendedPipeline;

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

  const detail = detailQ.data;
  const session = detail?.session;

  // Map questions inline to their originating agent message seq (D1)
  const questionsByMessage = useMemo(() => {
    const map = new Map<number, NonNullable<typeof detail>["questions"]>();
    if (!detail) return map;
    const firstAgentSeq = detail.messages.find((m) => m.role === "agent")?.seq ?? detail.messages[0]?.seq ?? -1;
    for (const q of detail.questions) {
      const targetSeq = q.message_seq ?? firstAgentSeq;
      const bucket = map.get(targetSeq) ?? [];
      bucket.push(q);
      map.set(targetSeq, bucket);
    }
    return map;
  }, [detail]);

  useEffect(() => {
    if (focusQuestionId && detail) {
      document.getElementById(`spec-q-${focusQuestionId}`)?.scrollIntoView?.({ behavior: "smooth", block: "center" });
    }
  }, [focusQuestionId, detail]);

  const busyAI = postMsg.isPending || regrill.isPending || resolveQ.isPending || escalateQ.isPending;

  // Catalogue view when no specId selected
  if (!specId) {
    return (
      <Page wide>
        <Crumbs go={go} items={[{ label: "Projects", to: "/" }, { label: pid, to: `/p/${pid}/runs` }, { label: "Specs & Chat" }]} />
        <PageHeader
          title="Specs & SDD Studio"
          description="Socratic 1-by-1 grill-me chat (PO ↔ Dev) in readonly sandbox before freezing SPEC.md and launching a governed run."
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
                  <DialogDescription>Opens a conversational grill-me session and drafts INTENT.md, SPEC.md, and PLAN.md.</DialogDescription>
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

  const openCount = (detail?.questions ?? []).filter((q) => q.status === "open").length;
  const escalatedCount = (detail?.questions ?? []).filter((q) => q.status === "escalated").length;
  const resolvedCount = (detail?.questions ?? []).filter((q) => q.status === "resolved").length;
  const locked = session?.status === "in_run" || session?.status === "archived";

  return (
    <Page wide>
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Crumbs
          go={go}
          items={[
            { label: "Projects", to: "/" },
            ...(fromInbox ? [{ label: "Inbox", to: inboxTarget }] : []),
            { label: pid, to: `/p/${pid}/runs` },
            { label: "Specs & Chat", to: `/p/${pid}/specs` },
            { label: specId },
          ]}
        />
        <div className="flex flex-wrap items-center gap-2">
          {fromInbox && (
            <Button variant="outline" size="sm" onClick={() => go(inboxTarget)}>
              <ArrowLeft className="size-3.5" /> Back to Inbox
            </Button>
          )}
          <Button
            variant="secondary"
            size="sm"
            disabled={busyAI || locked}
            onClick={() => regrill.mutate("grill")}
          >
            <Sparkles className="size-3.5 text-primary" />
            {regrill.isPending ? "Grilling…" : "Ask AI analyst"}
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={busyAI || locked}
            onClick={() => regrill.mutate("challenge")}
          >
            <Flame className="size-3.5 text-warning" />
            Challenge spec (Red-team)
          </Button>
          <Button variant="outline" size="sm" onClick={() => go(`/p/${pid}/specs`)}>
            <ArrowLeft className="size-3.5" /> All specs
          </Button>
        </div>
      </div>

      {detailQ.isError && <ErrorAlert title="Could not load spec session">{detailQ.error.message}</ErrorAlert>}
      {regrill.error && <ErrorAlert title="AI analyst turn failed">{regrill.error.message}</ErrorAlert>}
      {resolveQ.error && <ErrorAlert title="Could not resolve question">{resolveQ.error.message}</ErrorAlert>}
      {reopenQ.error && <ErrorAlert title="Could not reopen question">{reopenQ.error.message}</ErrorAlert>}
      {saveDocs.error && <ErrorAlert title="Could not save document">{saveDocs.error.message}</ErrorAlert>}
      {detailQ.isPending && <Skeleton className="h-72" />}

      {detail && session && (
        <>
          <PageHeader
            title={session.title}
            description={`SDD Studio (readonly · 1-by-1 grill-me) · specLevel ${session.spec_level} · created by ${session.created_by}`}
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
            {/* LEFT: Unified Conversational Thread with inline grill-me decision blocks (D1) */}
            <Card className="rounded-2xl">
              <CardHeader className="gap-3 border-b pb-3">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <CardTitle className="text-base">Refinement conversation</CardTitle>
                  <div className="flex flex-wrap items-center gap-1.5 text-xs">
                    <Badge variant="outline" className="font-mono">{openCount} open</Badge>
                    {escalatedCount > 0 && <StatusBadge state="wait">{escalatedCount} escalated</StatusBadge>}
                    <Badge variant="secondary" className="font-mono">{resolvedCount} resolved</Badge>
                  </div>
                </div>
                {detail.questions.length > 0 && (
                  <div className="flex flex-wrap items-center gap-1.5">
                    {detail.questions.map((q) => (
                      <button
                        key={q.question_id}
                        type="button"
                        onClick={() =>
                          document.getElementById(`spec-q-${q.question_id}`)?.scrollIntoView?.({ behavior: "smooth", block: "center" })
                        }
                        className={cn(
                          "inline-flex items-center gap-1 rounded-full border px-2 py-0.5 font-mono text-[11px] transition-colors",
                          q.status === "resolved" && "border-success/40 bg-success/10 text-success",
                          q.status === "escalated" && "border-warning/60 bg-warning/10 text-warning",
                          q.status === "open" && "border-primary/40 bg-primary/10 text-primary",
                        )}
                      >
                        {q.code} · {q.status}
                      </button>
                    ))}
                  </div>
                )}
              </CardHeader>
              <CardContent className="grid gap-3 pt-4">
                {detail.messages.map((m) => {
                  const inlineQs = questionsByMessage.get(m.seq) ?? [];
                  return (
                    <div
                      key={m.seq}
                      className={cn(
                        "grid gap-2.5 rounded-xl border p-3.5 text-sm",
                        m.role === "agent" && "border-primary/20 bg-primary/[0.02]",
                        m.role === "decision" && "border-success/30 bg-success/[0.03]",
                        m.role === "escalation" && "border-warning/40 bg-warning/[0.04]",
                        m.role === "reopen" && "border-warning/40 bg-warning/[0.03]",
                        m.role === "edit" && "border-muted bg-muted/30",
                      )}
                    >
                      <div className="flex items-center justify-between text-xs text-muted-foreground">
                        <span className="font-medium text-foreground">{m.author}</span>
                        <span className="font-mono">{m.at}</span>
                      </div>
                      <Markdown>{m.content}</Markdown>

                      {/* Inline grill-me question blocks attached to this agent turn */}
                      {inlineQs.map((q) => {
                        const highlighted = focusQuestionId === q.question_id;
                        const isReplying = replyOpenQid === q.question_id;
                        const altEscalateRole = q.owner_role === "tech_lead" ? "product_owner" : "tech_lead";
                        return (
                          <div
                            key={q.question_id}
                            id={`spec-q-${q.question_id}`}
                            className={cn(
                              "grid gap-2.5 rounded-xl border bg-card p-3",
                              q.status === "resolved" && "border-success/40",
                              q.status === "escalated" && "border-warning/60 bg-warning/[0.03]",
                              q.status === "open" && "border-primary/40",
                              highlighted && "ring-2 ring-primary",
                            )}
                          >
                            <div className="flex flex-wrap items-center justify-between gap-2">
                              <div className="flex flex-wrap items-center gap-1.5">
                                <Badge variant="secondary" className="font-mono text-xs">{q.code}</Badge>
                                <Badge variant="outline" className="font-mono text-xs">{q.owner_role}</Badge>
                                <span className="font-medium">{q.title}</span>
                              </div>
                              <StatusBadge state={q.status === "resolved" ? "ok" : q.status === "escalated" ? "wait" : "idle"}>
                                {q.status}
                              </StatusBadge>
                            </div>
                            <p className="text-xs text-muted-foreground">{q.body}</p>
                            {q.recommendation && (
                              <div className="rounded-r-lg border-l-[3px] border-l-primary bg-primary/[0.05] px-3 py-1.5 text-xs">
                                <b>Recommendation:</b> {q.recommendation}
                              </div>
                            )}
                            {q.decision && (
                              <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-muted-foreground">
                                <span>
                                  <b>Decision:</b> {q.decision} · signed by <span className="text-foreground">{q.decided_by}</span>
                                </span>
                                {!locked && (
                                  <Button
                                    type="button"
                                    size="sm"
                                    variant="ghost"
                                    className="h-7 px-2 text-xs"
                                    disabled={reopenQ.isPending}
                                    onClick={() => reopenQ.mutate(q.question_id)}
                                  >
                                    <RotateCcw className="size-3" /> Reopen
                                  </Button>
                                )}
                              </div>
                            )}
                            {q.status !== "resolved" && !locked && (
                              <div className="grid gap-2">
                                <div className="flex flex-wrap gap-2">
                                  <Button
                                    type="button"
                                    size="sm"
                                    disabled={busyAI}
                                    onClick={() =>
                                      resolveQ.mutate({ qid: q.question_id, decision: q.recommendation, continueGrill: true })
                                    }
                                  >
                                    <Check className="size-3.5" /> Accept
                                  </Button>
                                  <Button
                                    type="button"
                                    size="sm"
                                    variant="outline"
                                    disabled={busyAI}
                                    onClick={() => {
                                      setReplyOpenQid(isReplying ? null : q.question_id);
                                      setReplyDraft("");
                                    }}
                                  >
                                    Reply / Challenge
                                  </Button>
                                  {q.status !== "escalated" && (
                                    <Button
                                      type="button"
                                      size="sm"
                                      variant="outline"
                                      disabled={busyAI}
                                      onClick={() =>
                                        escalateQ.mutate({
                                          qid: q.question_id,
                                          targetRole: q.owner_role === "product_owner" ? "tech_lead" : altEscalateRole,
                                        })
                                      }
                                    >
                                      <Share2 className="size-3.5" /> Escalate → {q.owner_role === "product_owner" ? "Tech Lead" : altEscalateRole}
                                    </Button>
                                  )}
                                </div>
                                {isReplying && (
                                  <div className="grid gap-2 rounded-lg border bg-muted/20 p-2.5">
                                    <Textarea
                                      rows={2}
                                      placeholder={`Your decision or challenge on ${q.code}…`}
                                      value={replyDraft}
                                      onChange={(e) => setReplyDraft(e.target.value)}
                                    />
                                    <div className="flex flex-wrap gap-2">
                                      <Button
                                        type="button"
                                        size="sm"
                                        disabled={busyAI || !replyDraft.trim()}
                                        onClick={() =>
                                          resolveQ.mutate({ qid: q.question_id, decision: replyDraft.trim(), continueGrill: true })
                                        }
                                      >
                                        Record custom decision
                                      </Button>
                                      <Button
                                        type="button"
                                        size="sm"
                                        variant="secondary"
                                        disabled={busyAI || !replyDraft.trim()}
                                        onClick={() =>
                                          postMsg.mutate(`@${q.code} [challenge]: ${replyDraft.trim()}`)
                                        }
                                      >
                                        Challenge in chat
                                      </Button>
                                    </div>
                                  </div>
                                )}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  );
                })}

                {busyAI && (
                  <div className="rounded-xl border border-primary/30 bg-primary/[0.04] px-3 py-2 text-xs text-primary">
                    {streamingText ? (
                      <div className="grid gap-1 text-foreground">
                        <span className="font-mono text-[10px] uppercase text-primary">AI analyst · streaming</span>
                        <Markdown>{streamingText}</Markdown>
                      </div>
                    ) : (
                      <>AI analyst is inspecting the repository &amp; approved memory (readonly)…</>
                    )}
                  </div>
                )}

                {!locked && (
                  <form
                    className="flex items-end gap-2 pt-2"
                    onSubmit={(e) => {
                      e.preventDefault();
                      if (chatInput.trim()) postMsg.mutate(undefined);
                    }}
                  >
                    <Textarea
                      rows={2}
                      placeholder={
                        session.status === "ready"
                          ? "Challenge this ready spec or add a constraint (reopens digest if needed)…"
                          : "Answer the current question, challenge a recommendation, or add context…"
                      }
                      value={chatInput}
                      onChange={(e) => setChatInput(e.target.value)}
                    />
                    <Button type="submit" disabled={busyAI || !chatInput.trim()}>
                      <Send className="size-4" />
                    </Button>
                  </form>
                )}
              </CardContent>
            </Card>

            {/* RIGHT: Live SDD Contract (preview + direct edit D5) + Confirmed Run Launch (D6) */}
            <div className="grid gap-4">
              {session.status === "ready" && (
                <Card className="rounded-2xl border-[1.5px] border-primary bg-primary/[0.05]">
                  <CardHeader className="pb-3">
                    <span className="font-mono text-[11px] font-medium tracking-wider uppercase text-primary">
                      Spec verified &amp; ready
                    </span>
                    <CardTitle className="text-base">Confirm &amp; launch governed run</CardTitle>
                    <CardDescription>
                      Freezes SPEC.md ({session.spec_sha256?.slice(0, 16)}…) and starts the selected pipeline. You can still challenge or edit SPEC.md before launching.
                    </CardDescription>
                  </CardHeader>
                  <CardContent className="grid gap-3">
                    <Field
                      id="launch-pipe"
                      label="Pipeline"
                      hint={
                        pipelines.includes("bootstrap") && !bootstrapCompleted
                          ? "Day-0 setup: run bootstrap first to generate ARCHITECTURE.md & project scaffolding; feature will be selected by default afterwards."
                          : undefined
                      }
                    >
                      <Select value={pipeline} onValueChange={setPipelineOverride}>
                        <SelectTrigger id="launch-pipe" className="bg-card"><SelectValue /></SelectTrigger>
                        <SelectContent>
                          {pipelines.map((p) => (
                            <SelectItem key={p} value={p}>
                              {p === "bootstrap" && !bootstrapCompleted
                                ? "bootstrap (Day-0 initial setup)"
                                : p === "bootstrap" && bootstrapCompleted
                                  ? "bootstrap (completed)"
                                  : p}
                            </SelectItem>
                          ))}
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
                      <Play className="size-4" /> {launch.isPending ? "Launching…" : `Confirm & launch ${pipeline}`}
                    </Button>
                  </CardContent>
                </Card>
              )}

              <Card className="rounded-2xl">
                <CardHeader className="flex-row items-center justify-between pb-2">
                  <CardTitle className="text-base">Live SDD Contract</CardTitle>
                  {!locked && editingDoc && (
                    <div className="flex items-center gap-1.5">
                      <Button type="button" size="sm" variant="outline" onClick={() => setEditingDoc(null)}>
                        Cancel
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        disabled={saveDocs.isPending}
                        onClick={() => {
                          if (editingDoc === "spec") saveDocs.mutate({ spec_md: docDraft });
                          if (editingDoc === "intent") saveDocs.mutate({ intent_md: docDraft });
                          if (editingDoc === "plan") saveDocs.mutate({ plan_md: docDraft });
                        }}
                      >
                        <Save className="size-3.5" /> Save
                      </Button>
                    </div>
                  )}
                </CardHeader>
                <CardContent>
                  <Tabs defaultValue="spec" className="gap-3" onValueChange={() => setEditingDoc(null)}>
                    <TabsList>
                      <TabsTrigger value="spec">SPEC.md</TabsTrigger>
                      <TabsTrigger value="intent">INTENT.md</TabsTrigger>
                      <TabsTrigger value="plan">PLAN.md</TabsTrigger>
                    </TabsList>
                    {(
                      [
                        ["spec", session.spec_md],
                        ["intent", session.intent_md],
                        ["plan", session.plan_md],
                      ] as const
                    ).map(([docKey, content]) => (
                      <TabsContent key={docKey} value={docKey} className="grid gap-2">
                        {!locked && editingDoc !== docKey && (
                          <div className="flex justify-end">
                            <Button
                              type="button"
                              size="sm"
                              variant="ghost"
                              className="h-7 px-2 text-xs"
                              onClick={() => {
                                setEditingDoc(docKey);
                                setDocDraft(content);
                              }}
                            >
                              <Edit3 className="size-3" /> Edit {docKey.toUpperCase()}.md
                            </Button>
                          </div>
                        )}
                        {editingDoc === docKey ? (
                          <Textarea
                            rows={14}
                            className="font-mono text-xs"
                            value={docDraft}
                            onChange={(e) => setDocDraft(e.target.value)}
                          />
                        ) : (
                          <Markdown>{content}</Markdown>
                        )}
                      </TabsContent>
                    ))}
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

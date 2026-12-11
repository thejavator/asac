import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeft, ArrowRight, Check, CircleCheckBig, Eye, FileDown, GitCommitHorizontal,
  Inbox, RotateCcw, ShieldAlert, ShieldCheck, Terminal, X,
} from "lucide-react";
import { useMemo, useState } from "react";
import { api, csrfHeader, unwrap } from "../api/client";
import {
  AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter,
  AlertDialogHeader, AlertDialogTitle, AlertDialogTrigger,
} from "@/components/ui/alert-dialog";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Breadcrumb, BreadcrumbItem, BreadcrumbLink, BreadcrumbList, BreadcrumbPage, BreadcrumbSeparator } from "@/components/ui/breadcrumb";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Progress } from "@/components/ui/progress";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { runState, stepLabel, stepState } from "@/lib/status";
import { Field, FormActions } from "../components/app/Form";
import { DeliverablePreview, type PreviewTarget } from "../components/DeliverablePreview";
import { Link } from "../components/Link";
import { Markdown } from "../components/Markdown";
import { PipelineFlow } from "../components/PipelineFlow";
import { StatusBadge } from "../components/StatusBadge";
import { TriggerLink } from "../components/TriggerLink";

const TABS = ["steps", "output", "deliverables", "hooks", "evidence", "audit"] as const;
type Tab = (typeof TABS)[number];

export function RunDetailPage({ pid, runId, me, go }: { pid: string; runId: string; me?: string; go: (to: string) => void }) {
  const params = new URLSearchParams(window.location.search);
  const fromInbox = params.get("from");
  const requestedGateId = params.get("gate");
  const inboxTarget = fromInbox === "project-inbox" ? `/p/${pid}/decisions` : "/decisions";

  const q = useQuery({
    queryKey: ["run", pid, runId],
    queryFn: () => unwrap(api.GET("/projects/{pid}/runs/{run_id}", { params: { path: { pid, run_id: runId } } })),
    // a run that is working refreshes by itself; a finished or waiting one does not
    refetchInterval: (query) => (query.state.data?.run.status === "running" ? 2000 : false),
  });
  const inboxQueue = useQuery({
    enabled: Boolean(fromInbox),
    queryKey: ["decisions", fromInbox === "project-inbox" ? pid : "all", false],
    queryFn: () =>
      unwrap(api.GET("/decisions", { params: { query: { project: fromInbox === "project-inbox" ? pid : undefined, mine: false } } })),
  });
  const qc = useQueryClient();
  const stop = useMutation({
    mutationFn: () => unwrap(api.POST("/projects/{pid}/runs/{run_id}/stop", { params: { path: { pid, run_id: runId } }, headers: csrfHeader() })),
    onSuccess: () => qc.invalidateQueries(),
  });
  const resume = useMutation({
    mutationFn: () => unwrap(api.POST("/projects/{pid}/runs/{run_id}/resume", { params: { path: { pid, run_id: runId } }, headers: csrfHeader() })),
    onSuccess: () => qc.invalidateQueries(),
  });
  const takeover = useMutation({
    mutationFn: () => unwrap(api.POST("/projects/{pid}/runs/{run_id}/takeover", { params: { path: { pid, run_id: runId } }, headers: csrfHeader() })),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["run", pid, runId] }),
  });
  const [comment, setComment] = useState("");
  const [selectedGateId, setSelectedGateId] = useState<string | null>(requestedGateId);
  const [tab, setTab] = useState<Tab>("steps");
  const [picked, setPicked] = useState<string>();
  const [preview, setPreview] = useState<PreviewTarget | null>(null);
  const decide = useMutation({
    mutationFn: ({ gateId, decision }: { gateId: string; decision: "approve" | "reject" }) =>
      unwrap(api.POST("/projects/{pid}/gates/{gate_id}/decision", {
        params: { path: { pid, gate_id: gateId } },
        body: { decision, comment },
        headers: csrfHeader(),
      })),
    onSuccess: () => {
      setComment("");
      void qc.invalidateQueries();
    },
  });

  const data = q.data;
  const outputs = useMemo(() => data?.audit.filter((a) => a.action === "runner.output") ?? [], [data]);
  const hooks = useMemo(() => data?.audit.filter((a) => a.action === "hook.passed" || a.action === "hook.failed") ?? [], [data]);
  const pendingGates = useMemo(() => (data?.gates ?? []).filter((g) => g.status === "pending"), [data]);
  const activeGate = useMemo(
    () => pendingGates.find((g) => g.gate_id === (selectedGateId ?? requestedGateId)) ?? pendingGates[0] ?? null,
    [pendingGates, selectedGateId, requestedGateId],
  );
  const nextInboxDecision = useMemo(() => {
    const list = inboxQueue.data ?? [];
    if (list.length === 0) return null;
    const idx = activeGate ? list.findIndex((g) => g.gate_id === activeGate.gate_id) : -1;
    if (idx >= 0) return list[idx + 1] ?? list.find((g) => g.gate_id !== activeGate?.gate_id) ?? null;
    return list.find((g) => g.run_id !== runId || g.project_id !== pid) ?? list[0] ?? null;
  }, [inboxQueue.data, activeGate, runId, pid]);

  if (q.isError) {
    return (
      <Alert variant="destructive" role="alert">
        <ShieldAlert />
        <AlertTitle>Could not load this run</AlertTitle>
        <AlertDescription>{q.error.message}</AlertDescription>
      </Alert>
    );
  }
  if (!data) return <RunSkeleton />;

  const { run, evidence, gates, audit, artifacts, spend } = data;
  const stepOutputs = data.step_outputs ?? {};
  const committedFiles = (data.files ?? []).filter((f) => !f.mounted);
  const crId = data.change_request?.id;
  const [runTone, runText] = runState(run.status);
  const done = run.steps.filter((s) => s.status === "completed").length;
  const approved = gates.filter((g) => g.status === "approved").length;
  const pending = pendingGates.length;
  const current = picked ?? activeGate?.step_id ?? run.steps.find((s) => s.status !== "completed" && s.status !== "pending")?.id ?? run.steps[0]?.id;
  const currentStep = run.steps.find((s) => s.id === current);
  const failedHooks = hooks.filter((h) => h.action === "hook.failed");
  const verificationEvents = audit.filter((a) =>
    a.action.startsWith("integrity.") || a.action.startsWith("verify.") || a.action.startsWith("attest.") || a.action === "gate.stale",
  );
  const live = run.status === "running" || run.status === "gate_waiting";
  const problem = run.status === "failed" || run.status === "blocked";

  const label: Record<Tab, string> = { steps: "Steps", output: "Output", deliverables: "Deliverables", hooks: "Hooks", evidence: "Evidence", audit: "Audit" };
  const totalDeliverables = committedFiles.length + artifacts.length;
  const outputCount = Math.max(outputs.length, Object.keys(stepOutputs).length);
  const count: Record<Tab, number | undefined> = {
    steps: undefined, output: outputCount || undefined, deliverables: totalDeliverables || undefined,
    hooks: hooks.length || undefined, evidence: evidence.length, audit: audit.length,
  };

  return (
    <div className="mx-auto grid w-full max-w-6xl grid-cols-[minmax(0,1fr)] gap-6">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <Breadcrumb>
          <BreadcrumbList>
            <BreadcrumbItem><BreadcrumbLink asChild><Link to="/" go={go}>Projects</Link></BreadcrumbLink></BreadcrumbItem>
            <BreadcrumbSeparator />
            {fromInbox && (
              <>
                <BreadcrumbItem><BreadcrumbLink asChild><Link to={inboxTarget} go={go}>Inbox</Link></BreadcrumbLink></BreadcrumbItem>
                <BreadcrumbSeparator />
              </>
            )}
            <BreadcrumbItem><BreadcrumbLink asChild><Link to={`/p/${pid}/runs`} go={go}>{pid}</Link></BreadcrumbLink></BreadcrumbItem>
            <BreadcrumbSeparator />
            <BreadcrumbItem><BreadcrumbPage className="font-mono text-sm">{run.run_id}</BreadcrumbPage></BreadcrumbItem>
          </BreadcrumbList>
        </Breadcrumb>
        {fromInbox && (
          <div className="flex flex-wrap items-center gap-2">
            <Button variant="outline" size="sm" onClick={() => go(inboxTarget)}>
              <ArrowLeft className="size-3.5" /> Back to Inbox
            </Button>
            {nextInboxDecision && (
              <Button
                variant="outline"
                size="sm"
                onClick={() =>
                  go(`/p/${nextInboxDecision.project_id}/runs/${nextInboxDecision.run_id}?gate=${encodeURIComponent(nextInboxDecision.gate_id)}&from=${fromInbox}`)
                }
              >
                Next decision <ArrowRight className="size-3.5" />
              </Button>
            )}
          </div>
        )}
      </div>

      {/* Title and actions */}
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="grid gap-3">
          <div className="flex flex-wrap items-center gap-3">
            <h1 id="run-h" className="text-3xl font-semibold tracking-tight">{run.pipeline}</h1>
            <StatusBadge state={runTone}>{runText}</StatusBadge>
          </div>
          <p className="text-sm text-muted-foreground">
            {done} of {run.steps.length} steps done
            {pending > 0 && <> · <span className="font-medium text-foreground">{pending} decision{pending > 1 ? "s" : ""} waiting</span></>}
            {run.status === "running" && <> · <span role="status">live, refreshing every 2 seconds</span></>}
          </p>
          <dl className="flex flex-wrap gap-2 text-sm">
            <Fact k="Run"><span className="font-mono">{run.run_id}</span></Fact>
            <Fact k="Pipeline">{run.pipeline}</Fact>
            {data.trigger && <Fact k="Trigger"><TriggerLink trigger={data.trigger} /></Fact>}
            {data.request && (
              <Fact k={`Request (${data.request.source})`}>
                <button
                  type="button"
                  className="inline-flex items-center gap-1.5 font-medium underline-offset-4 hover:underline"
                  onClick={() => {
                    setPreview({ kind: "artifact", name: "REQUEST.md" });
                    setTab("deliverables");
                  }}
                >
                  <span>{data.request.title || "REQUEST.md"}</span>
                  <Eye className="size-3.5 text-muted-foreground" />
                </button>
              </Fact>
            )}
            {data.change_request && (
              <Fact k="MR/PR">
                <a
                  href={data.change_request.url}
                  target="_blank"
                  rel="noreferrer"
                  className="font-mono underline-offset-4 hover:underline"
                >
                  #{data.change_request.id} {data.change_request.merged ? "(merged)" : "(open)"}
                </a>
              </Fact>
            )}
            <Fact k="Created"><span className="font-mono">{run.created_at}</span></Fact>
          </dl>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {run.status !== "completed" && run.status !== "killed" && (
            <Button
              type="button"
              variant="outline"
              disabled={takeover.isPending}
              onClick={() => takeover.mutate()}
            >
              <Terminal className="size-4" />
              {takeover.isPending ? "Preparing…" : "Take over in CLI"}
            </Button>
          )}
          {problem && (
            <Button onClick={() => resume.mutate()} disabled={resume.isPending}>
              <RotateCcw className="size-4" />
              {resume.isPending ? "Resuming…" : "Resume run"}
            </Button>
          )}
          {live && (
            <AlertDialog>
              <AlertDialogTrigger asChild>
                <Button variant="destructive" disabled={stop.isPending}>Stop run</Button>
              </AlertDialogTrigger>
              <AlertDialogContent>
                <AlertDialogHeader>
                  <AlertDialogTitle>Stop this run?</AlertDialogTitle>
                  <AlertDialogDescription>It cannot be resumed. The stop is written to the audit trail.</AlertDialogDescription>
                </AlertDialogHeader>
                <AlertDialogFooter>
                  <AlertDialogCancel>Keep running</AlertDialogCancel>
                  <AlertDialogAction onClick={() => stop.mutate()}>Stop run</AlertDialogAction>
                </AlertDialogFooter>
              </AlertDialogContent>
            </AlertDialog>
          )}
        </div>
      </header>

      {resume.isError && (
        <Alert variant="destructive" role="alert">
          <AlertTitle>Could not resume the run</AlertTitle>
          <AlertDescription>{resume.error.message}</AlertDescription>
        </Alert>
      )}

      {takeover.data && (
        <Alert className="border-primary/40 bg-primary/[0.04]">
          <Terminal className="text-primary" />
          <AlertTitle>Run handed off to local CLI (outbound pull under R1)</AlertTitle>
          <AlertDescription className="grid gap-1.5">
            <p className="text-xs text-muted-foreground">
              Run this command on your workstation to continue locally, then push and submit for worker P8 re-verification:
            </p>
            <code className="block rounded-md border bg-card px-3 py-2 font-mono text-xs">
              {takeover.data.cli_command}
            </code>
          </AlertDescription>
        </Alert>
      )}

      {takeover.isError && (
        <Alert variant="destructive" role="alert">
          <AlertTitle>Could not take over the run</AlertTitle>
          <AlertDescription>{takeover.error.message}</AlertDescription>
        </Alert>
      )}

      {stop.isError && (
        <Alert variant="destructive" role="alert">
          <AlertTitle>Could not stop the run</AlertTitle>
          <AlertDescription>{stop.error.message}</AlertDescription>
        </Alert>
      )}

      {problem && failedHooks.length > 0 && (
        <Alert variant="destructive" role="alert">
          <ShieldAlert />
          <AlertTitle>{failedHooks.length === 1 ? "A hook blocked this run" : `${failedHooks.length} hooks failed`}</AlertTitle>
          <AlertDescription>
            <span>
              <span className="font-mono">{hookMoment(failedHooks[0]!.detail.split("\n")[0]!).name}</span>{" "}
              failed at <b>{stepLabel(failedHooks[0]!.step_id ?? "", crId)}</b>. Open the Hooks tab for its output.
            </span>
          </AlertDescription>
        </Alert>
      )}

      {/* Inline Decision Panel: prototype indigo wash card directly inside the Run screen */}
      {activeGate && (
        <Card id="decision-panel" className="rounded-2xl border-[1.5px] border-primary bg-primary/[0.045] shadow-xs">
          <CardHeader className="pb-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-[11px] font-medium tracking-wider uppercase text-primary">
                  Decision required · {activeGate.role ?? "any role"}
                </span>
                {activeGate.subject && (
                  <Badge variant="outline" className="bg-card font-mono text-xs" title={activeGate.subject}>
                    commit {activeGate.subject.slice(0, 12)}
                  </Badge>
                )}
                {activeGate.action_digest && (
                  <Badge variant="outline" className="bg-card font-mono text-xs" title={activeGate.action_digest}>
                    digest {activeGate.action_digest.slice(0, 12)}
                  </Badge>
                )}
              </div>
              {pendingGates.length > 1 && (
                <div className="flex flex-wrap items-center gap-1.5">
                  {pendingGates.map((g) => (
                    <Button
                      key={g.gate_id}
                      type="button"
                      size="sm"
                      variant={g.gate_id === activeGate.gate_id ? "default" : "outline"}
                      onClick={() => { setSelectedGateId(g.gate_id); setPicked(g.step_id); }}
                    >
                      {stepLabel(g.step_id, crId)}
                    </Button>
                  ))}
                </div>
              )}
            </div>
            <CardTitle className="text-lg font-medium">Approve {stepLabel(activeGate.step_id, crId)}</CardTitle>
            <CardDescription>
              Gate <span className="font-mono text-xs">{activeGate.gate_id}</span> · requested <span className="font-mono text-xs">{activeGate.requested_at}</span>
              {activeGate.timeout_at && <> · due <span className="font-mono text-xs">{activeGate.timeout_at}</span></>}
              {activeGate.expires_at && <> · expires <span className="font-mono text-xs">{activeGate.expires_at}</span></>}
            </CardDescription>
          </CardHeader>
          <CardContent className="grid gap-4">
            {activeGate.can_decide ? (
              <form
                className="grid gap-4"
                onSubmit={(e) => {
                  e.preventDefault();
                  decide.mutate({ gateId: activeGate.gate_id, decision: "approve" });
                }}
              >
                <Field id="run-decision-comment" label="Decision comment" hint="Optional on approval; required when rejecting so the agent gets clear revision guidance.">
                  <Textarea
                    id="run-decision-comment"
                    name="comment"
                    rows={2}
                    maxLength={500}
                    className="border-primary/30 bg-card"
                    placeholder="Add review notes or requested changes…"
                    value={comment}
                    onChange={(e) => setComment(e.target.value)}
                  />
                </Field>
                {decide.isError && (
                  <Alert variant="destructive" role="alert">
                    <AlertTitle>Could not record the decision</AlertTitle>
                    <AlertDescription>{decide.error.message}</AlertDescription>
                  </Alert>
                )}
                <FormActions note={me ? `Signed as ${me}` : "Signed with your authenticated identity"}>
                  <Button type="submit" disabled={decide.isPending} className="shadow-sm shadow-primary/25">
                    <Check className="size-4" /> Approve {stepLabel(activeGate.step_id, crId)}
                  </Button>
                  <Button
                    type="button"
                    variant="outline"
                    className="border-destructive/40 bg-card text-destructive hover:bg-destructive/10 hover:text-destructive"
                    disabled={decide.isPending || !comment.trim()}
                    onClick={() => decide.mutate({ gateId: activeGate.gate_id, decision: "reject" })}
                  >
                    <X className="size-4" /> Reject
                  </Button>
                </FormActions>
              </form>
            ) : (
              <Alert className="bg-card">
                <Inbox />
                <AlertTitle>You can inspect this run, not sign this gate</AlertTitle>
                <AlertDescription>
                  Signing this decision requires the role <b>{activeGate.role}</b>.
                </AlertDescription>
              </Alert>
            )}
          </CardContent>
        </Card>
      )}

      {/* 4 separate KPI cards matching portal-shadcn-full.html */}
      <dl aria-label="Run metrics" className="grid grid-cols-2 gap-4 lg:grid-cols-4">
        <Metric title="Steps done" value={`${done}`} of={`/${run.steps.length}`} note={`${run.steps.length ? Math.round((done / run.steps.length) * 100) : 0}% complete`}>
          <Progress value={run.steps.length ? (done / run.steps.length) * 100 : 0} aria-label="Steps done" className="mt-2 h-2" />
        </Metric>
        <Metric
          title="Decisions"
          value={String(approved)}
          of={gates.length ? `/${gates.length}` : undefined}
          note={pending ? `${pending} waiting for sign-off` : "All gates approved"}
          highlight={pending > 0}
        />
        <Metric
          title="Evidence"
          value={String(evidence.length)}
          note={`${evidence.filter((e) => e.approved_by).length} approved by a person`}
        />
        <Metric
          title="Spend"
          value={`$${spend.cost_usd.toFixed(2)}`}
          note={`${spend.tokens.toLocaleString("en")} tokens`}
        />
      </dl>

      {/* Pipeline */}
      <Card className="py-3">
        <CardContent className="px-4">
          <PipelineFlow steps={run.steps} current={current} changeRequestId={crId} onPick={(id) => { setPicked(id); setTab("steps"); }} />
        </CardContent>
      </Card>

      {/* Tabs */}
      <Tabs value={tab} onValueChange={(v) => setTab(v as Tab)} className="gap-4">
        <TabsList aria-label="Run sections" className="h-auto min-h-11 w-full flex-wrap justify-start sm:w-fit">
          {TABS.map((t) => (
            <TabsTrigger key={t} value={t} className="flex-none gap-2 px-3 text-sm sm:px-4">
              {label[t]}
              {count[t] !== undefined && (
                <Badge variant="secondary" className={t === "hooks" && failedHooks.length ? "bg-destructive/10 text-destructive" : ""}>{count[t]}</Badge>
              )}
            </TabsTrigger>
          ))}
        </TabsList>

        {/* STEPS */}
        <TabsContent value="steps" className="grid grid-cols-[minmax(0,1fr)] items-start gap-4 lg:grid-cols-[16rem_minmax(0,1fr)]">
          <Card className="gap-0 py-0">
            <ol aria-label="Steps" className="divide-y">
              {run.steps.map((s) => {
                const [state, text] = stepState(s.status);
                return (
                  <li key={s.id}>
                    <button
                      type="button"
                      onClick={() => setPicked(s.id)}
                      aria-current={s.id === current ? "step" : undefined}
                      className="flex w-full items-center gap-3 px-4 py-3 text-left transition-colors hover:bg-accent focus-visible:bg-accent focus-visible:outline-none aria-[current=step]:bg-accent"
                    >
                      <StatusBadge state={state} className="shrink-0">{text}</StatusBadge>
                      <span className="min-w-0 truncate text-sm font-medium">{stepLabel(s.id, crId)}</span>
                    </button>
                  </li>
                );
              })}
            </ol>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-3 text-xl">
                {current ? stepLabel(current, crId) : ""}
                {currentStep && <StatusBadge state={stepState(currentStep.status)[0]}>{stepState(currentStep.status)[1]}</StatusBadge>}
              </CardTitle>
              <CardDescription>
                {hooks.filter((h) => h.step_id === current).length} hook result(s) · {outputs.filter((o) => o.step_id === current).length} runner output(s) ·{" "}
                {artifacts.filter((a) => a.step_id === current).length} file(s)
              </CardDescription>
            </CardHeader>
            <CardContent className="grid gap-6">
              {gates.filter((g) => g.step_id === current).map((g) => (
                <div key={g.gate_id} className="flex flex-wrap items-center gap-2 rounded-lg border p-3 text-sm">
                  <CircleCheckBig className="size-4 text-muted-foreground" />
                  <span>Gate <span className="font-mono">{g.gate_id}</span> · {g.role ?? "any role"}</span>
                  <StatusBadge state={g.status === "pending" ? "wait" : g.status === "approved" ? "ok" : "bad"}>{g.status}</StatusBadge>
                  {g.comment && <span className="text-muted-foreground">“{g.comment}”</span>}
                  {g.status === "pending" && g.can_decide && (
                    <Button
                      type="button"
                      size="sm"
                      className="ml-auto"
                      onClick={() => {
                        setSelectedGateId(g.gate_id);
                        document.getElementById("decision-panel")?.scrollIntoView({ behavior: "smooth", block: "center" });
                      }}
                    >
                      Review & decide above
                    </Button>
                  )}
                </div>
              ))}

              <StepSection title="Hooks" icon={<ShieldAlert className="size-4" />} empty="No hook has run for this step.">
                {hooks.filter((h) => h.step_id === current).map((h) => <HookRow key={h.seq} h={h} />)}
              </StepSection>

              <StepSection title="Agent output" icon={<Terminal className="size-4" />} empty="No agent output recorded for this step.">
                {current && stepOutputs[current]
                  ? [<Markdown key={`out-${current}`}>{stepOutputs[current]}</Markdown>]
                  : outputs.filter((o) => o.step_id === current).map((o) => <OutputBlock key={o.seq} detail={o.detail} />)}
              </StepSection>

              <StepSection title="Files" icon={<FileDown className="size-4" />} empty="No file was stored by this step.">
                {[
                  ...committedFiles
                    .filter((f) => f.step_id === current)
                    .map((f) => (
                      <div key={`${f.commit_sha}:${f.path}`} className="flex flex-wrap items-center gap-3 rounded-lg border p-3 text-sm">
                        <Badge variant={f.change === "deleted" ? "destructive" : "secondary"} className="w-6 justify-center font-mono">
                          {f.change === "added" ? "+" : f.change === "deleted" ? "−" : "~"}
                        </Badge>
                        <span className="font-mono font-medium break-all">{f.path}</span>
                        <span className="font-mono text-xs text-muted-foreground">{f.commit_sha.slice(0, 12)}</span>
                        {f.change !== "deleted" && (
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            className="ml-auto"
                            onClick={() => setPreview({ kind: "file", sha: f.commit_sha, path: f.path })}
                          >
                            <Eye className="size-3.5" /> View
                          </Button>
                        )}
                      </div>
                    )),
                  ...artifacts
                    .filter((a) => a.step_id === current)
                    .map((a) => (
                      <ArtifactRow
                        key={a.name}
                        a={a}
                        href={artifactHref(pid, run.run_id, a.name)}
                        onView={() => setPreview({ kind: "artifact", name: a.name })}
                      />
                    )),
                ]}
              </StepSection>
              {preview && <DeliverablePreview pid={pid} runId={run.run_id} target={preview} onClose={() => setPreview(null)} />}
            </CardContent>
          </Card>
        </TabsContent>

        {/* OUTPUT */}
        <TabsContent value="output">
          <Card>
            <CardHeader><CardTitle>Agent output</CardTitle><CardDescription>What each step reported when executed automatically by ASAC (autorun or delegate).</CardDescription></CardHeader>
            <CardContent className="grid gap-4">
              {Object.keys(stepOutputs).length > 0 ? (
                Object.entries(stepOutputs).map(([sid, text]) => (
                  <div key={sid} className="grid gap-2">
                    <p className="text-sm font-semibold">{sid}</p>
                    <Markdown>{text}</Markdown>
                  </div>
                ))
              ) : outputs.length === 0 ? (
                <Empty>No automated agent output has been recorded yet.</Empty>
              ) : (
                outputs.map((o) => (
                  <div key={o.seq} className="grid gap-2">
                    <p className="text-sm"><b>{o.step_id}</b> <span className="font-mono text-muted-foreground">{o.detail.split("\n")[0]}</span></p>
                    <OutputBlock detail={o.detail} />
                  </div>
                ))
              )}
            </CardContent>
          </Card>
        </TabsContent>

        {/* DELIVERABLES */}
        <TabsContent value="deliverables" className="grid gap-4">
          {preview && (
            <DeliverablePreview pid={pid} runId={run.run_id} target={preview} onClose={() => setPreview(null)} />
          )}

          <Card className="gap-0 overflow-hidden pb-0">
            <CardHeader className="pb-4">
              <CardTitle>Committed files</CardTitle>
              <CardDescription>Files produced and committed by each step of this run.</CardDescription>
            </CardHeader>
            {committedFiles.length === 0 ? (
              <CardContent className="pb-6"><Empty>No step commits recorded yet.</Empty></CardContent>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">File</TableHead>
                    <TableHead>Step</TableHead>
                    <TableHead>Change</TableHead>
                    <TableHead className="hidden md:table-cell">Commit</TableHead>
                    <TableHead className="pr-6 text-right">Content</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {committedFiles.map((f) => (
                    <TableRow key={`${f.commit_sha}:${f.path}`}>
                      <TableCell className="pl-6 font-mono text-xs font-medium break-all">{f.path}</TableCell>
                      <TableCell>{f.step_id}</TableCell>
                      <TableCell><Badge variant={f.change === "deleted" ? "destructive" : "secondary"}>{f.change}</Badge></TableCell>
                      <TableCell className="hidden font-mono text-xs text-muted-foreground md:table-cell">{f.commit_sha.slice(0, 12)}</TableCell>
                      <TableCell className="pr-6 text-right">
                        {f.change !== "deleted" && (
                          <Button
                            type="button"
                            variant="outline"
                            size="sm"
                            onClick={() => setPreview({ kind: "file", sha: f.commit_sha, path: f.path })}
                          >
                            <Eye className="size-3.5" /> View
                          </Button>
                        )}
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </Card>

          <Card className="gap-0 overflow-hidden pb-0">
            <CardHeader className="pb-4"><CardTitle>Stored artifacts</CardTitle><CardDescription>Request, logs, and files archived by this run.</CardDescription></CardHeader>
            {artifacts.length === 0 ? <CardContent className="pb-6"><Empty>No artifacts were stored for this run.</Empty></CardContent> : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">File</TableHead>
                    <TableHead>Step</TableHead>
                    <TableHead>Size</TableHead>
                    <TableHead className="hidden md:table-cell">SHA-256</TableHead>
                    <TableHead className="pr-6 text-right">Actions</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {artifacts.map((a) => (
                    <TableRow key={a.name}>
                      <TableCell className="pl-6 font-mono text-xs font-medium">{a.name}</TableCell>
                      <TableCell>{a.step_id}</TableCell>
                      <TableCell className="font-mono">{a.size.toLocaleString("en")} B</TableCell>
                      <TableCell className="hidden font-mono text-muted-foreground md:table-cell">{a.sha256.slice(0, 16)}…</TableCell>
                      <TableCell className="pr-6 text-right whitespace-nowrap">
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          className="mr-2"
                          onClick={() => setPreview({ kind: "artifact", name: a.name })}
                        >
                          <Eye className="size-3.5" /> View
                        </Button>
                        <Button asChild variant="ghost" size="sm">
                          <a href={artifactHref(pid, run.run_id, a.name)} download>Download</a>
                        </Button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </Card>
        </TabsContent>

        {/* HOOKS */}
        <TabsContent value="hooks">
          <Card>
            <CardHeader><CardTitle>Hook results</CardTitle><CardDescription>Checks that ran before or after a step.</CardDescription></CardHeader>
            <CardContent className="grid gap-3">
              {hooks.length === 0 ? <Empty>No hook has run for this run.</Empty> : hooks.map((h) => <HookRow key={h.seq} h={h} showStep />)}
            </CardContent>
          </Card>
        </TabsContent>

        {/* EVIDENCE */}
        <TabsContent value="evidence" className="grid gap-4">
          <Card>
            <CardHeader>
              <CardTitle>Evidence chain</CardTitle>
              <CardDescription>Typed evidence produced by each step, human sign-offs, and cryptographic bindings.</CardDescription>
            </CardHeader>
            <CardContent>
              {evidence.length === 0 ? <Empty>No evidence yet.</Empty> : (
                <ol className="relative grid gap-5 border-l pl-6">
                  {evidence.map((e) => (
                    <li key={e.evidence_id} className="relative">
                      <span
                        aria-hidden="true"
                        className={`absolute top-1 -left-[1.9rem] size-3 rounded-full border-2 bg-background ${e.bootstrapped ? "border-dashed border-muted-foreground" : e.approved_by ? "border-success" : "border-foreground"}`}
                      />
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="font-mono text-sm font-medium">{e.evidence_id}</span>
                        <Badge variant="outline">{e.bootstrapped ? "bootstrapped" : e.approved_by ? "approved by a person" : "produced by a step"}</Badge>
                      </div>
                      <p className="mt-1 text-sm text-muted-foreground">
                        {e.bootstrapped ? "Bootstrapped" : <>Produced by <b className="text-foreground">{e.produced_by}</b></>}
                        {e.approved_by && <> · approved by <b className="text-foreground">{e.approved_by}</b></>}
                        {" · "}<span className="font-mono">{e.at}</span>
                      </p>
                    </li>
                  ))}
                </ol>
              )}
            </CardContent>
          </Card>

          <Card>
            <CardHeader>
              <CardTitle className="flex items-center gap-2 text-base">
                <ShieldCheck className="size-4 text-success" />
                Gate bindings & integrity signals
              </CardTitle>
              <CardDescription>Action digests, commit bindings, and rule-integrity checks recorded for this run.</CardDescription>
            </CardHeader>
            <CardContent className="grid gap-3">
              {gates.length === 0 && verificationEvents.length === 0 ? (
                <Empty>No gate or verification signal recorded yet.</Empty>
              ) : (
                <>
                  {gates.map((g) => (
                    <div key={g.gate_id} className="flex flex-wrap items-center gap-2 rounded-lg border p-3 text-sm">
                      <StatusBadge state={g.status === "approved" ? "ok" : g.status === "pending" ? "wait" : "bad"}>
                        {g.status}
                      </StatusBadge>
                      <span className="font-medium">{stepLabel(g.step_id, crId)}</span>
                      <span className="font-mono text-xs text-muted-foreground">{g.gate_id}</span>
                      {g.subject && <Badge variant="secondary" className="font-mono text-xs">sha {g.subject.slice(0, 12)}</Badge>}
                      {g.action_digest && <Badge variant="outline" className="font-mono text-xs">digest {g.action_digest.slice(0, 12)}</Badge>}
                      {g.decided_by && (
                        <span className="ml-auto text-xs text-muted-foreground">
                          signed by <b className="text-foreground">{g.decided_by}</b>
                        </span>
                      )}
                    </div>
                  ))}
                  {verificationEvents.map((ev) => (
                    <div key={ev.seq} className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs">
                      <StatusBadge state={ev.action === "integrity.verified" ? "ok" : ev.action === "gate.stale" ? "wait" : "bad"}>
                        {ev.action}
                      </StatusBadge>
                      {ev.step_id && <span className="font-medium">{stepLabel(ev.step_id, crId)}</span>}
                      <span className="text-muted-foreground">{ev.detail}</span>
                      <span className="ml-auto font-mono text-muted-foreground">{ev.at}</span>
                    </div>
                  ))}
                </>
              )}
            </CardContent>
          </Card>
        </TabsContent>

        {/* AUDIT */}
        <TabsContent value="audit">
          <Card className="gap-0 overflow-hidden pb-0">
            <CardHeader className="pb-4"><CardTitle>Audit trail</CardTitle><CardDescription>Every action on this run, in order.</CardDescription></CardHeader>
            <Table>
              <TableHeader>
                <TableRow><TableHead className="hidden pl-6 md:table-cell">When</TableHead><TableHead>Who</TableHead><TableHead>Action</TableHead><TableHead>Detail</TableHead></TableRow>
              </TableHeader>
              <TableBody>
                {audit.map((a) => (
                  <TableRow key={a.seq}>
                    <TableCell className="hidden pl-6 font-mono text-muted-foreground md:table-cell">{a.at}</TableCell>
                    <TableCell>{a.actor}</TableCell>
                    <TableCell className="font-mono">{a.action}</TableCell>
                    <TableCell className="max-w-md whitespace-normal break-words">
                      {a.detail.length > 120 ? (
                        <Tooltip>
                          <TooltipTrigger asChild><span className="cursor-default">{a.detail.slice(0, 120)}…</span></TooltipTrigger>
                          <TooltipContent className="max-w-sm whitespace-pre-wrap break-words">{a.detail}</TooltipContent>
                        </Tooltip>
                      ) : a.detail}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </Card>
        </TabsContent>
      </Tabs>
    </div>
  );
}

const artifactHref = (pid: string, runId: string, name: string) =>
  `/api/v1/projects/${encodeURIComponent(pid)}/runs/${encodeURIComponent(runId)}/artifacts/${encodeURIComponent(name)}`;

function Fact({ k, children }: { k: string; children: React.ReactNode }) {
  return (
    <div className="inline-flex items-center gap-2 rounded-md border bg-card px-2.5 py-1">
      <dt className="text-xs text-muted-foreground">{k}</dt>
      <dd className="m-0">{children}</dd>
    </div>
  );
}

function Metric({
  title, value, of, note, highlight, children,
}: { title: string; value: string; of?: string; note?: string; highlight?: boolean; children?: React.ReactNode }) {
  return (
    <div className={`grid gap-1 rounded-2xl border bg-card p-4 ${highlight ? "border-warning/60 bg-warning/[0.04]" : "border-border"}`}>
      <dt className="text-[13px] text-muted-foreground">{title}</dt>
      <dd className="m-0 mt-1 flex items-baseline gap-0.5">
        <span className="text-3xl font-medium tracking-tight tabular-nums">{value}</span>
        {of && <span className="text-2xl font-normal text-muted-foreground/60 tabular-nums">{of}</span>}
      </dd>
      {note && <p className="m-0 mt-1 truncate text-xs text-muted-foreground">{note}</p>}
      {children}
    </div>
  );
}

function StepSection({ title, icon, empty, children }: { title: string; icon: React.ReactNode; empty: string; children: React.ReactNode[] }) {
  const has = children.length > 0;
  return (
    <section className="grid gap-3">
      <h3 className="flex items-center gap-2 text-sm font-medium">{icon}{title}</h3>
      {has ? <div className="grid gap-3">{children}</div> : <p className="text-sm text-muted-foreground">{empty}</p>}
    </section>
  );
}

function HookRow({ h, showStep }: { h: { seq: number; action: string; step_id?: string | null; detail: string }; showStep?: boolean }) {
  const [head, ...rest] = h.detail.split("\n");
  const { name, moment } = hookMoment(head!);
  const ok = h.action === "hook.passed";
  return (
    <div className="grid gap-2 rounded-lg border p-3">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <StatusBadge state={ok ? "ok" : "bad"}>{ok ? "Passed" : "Failed"}</StatusBadge>
        <span className="font-mono font-medium">{name}</span>
        <span className="text-muted-foreground">{moment}{showStep && <> <b className="text-foreground">{h.step_id}</b></>}</span>
      </div>
      {rest.length > 0 && <OutputBlock detail={h.detail} />}
    </div>
  );
}

/** The first line of a runner/hook detail is a header; the rest is the output. */
function OutputBlock({ detail }: { detail: string }) {
  const text = detail.split("\n").slice(1).join("\n");
  if (!text.trim()) return null;
  return (
    <pre tabIndex={0} className="max-h-72 overflow-auto rounded-lg border bg-muted/50 p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none">
      {text}
    </pre>
  );
}

function ArtifactRow({ a, href, onView }: { a: { name: string; size: number; sha256: string }; href: string; onView: () => void }) {
  return (
    <div className="flex flex-wrap items-center gap-3 rounded-lg border p-3 text-sm">
      <GitCommitHorizontal className="size-4 text-muted-foreground" />
      <a className="font-mono font-medium underline-offset-4 hover:underline" href={href} download>{a.name}</a>
      <span className="font-mono text-xs text-muted-foreground">{a.size.toLocaleString("en")} B</span>
      <span className="font-mono text-xs text-muted-foreground">sha256:{a.sha256.slice(0, 12)}</span>
      <Button type="button" variant="outline" size="sm" className="ml-auto" onClick={onView}>
        <Eye className="size-3.5" /> View
      </Button>
    </div>
  );
}

function Empty({ children }: { children: React.ReactNode }) {
  return <p className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">{children}</p>;
}

function RunSkeleton() {
  return (
    <div className="mx-auto grid w-full max-w-6xl grid-cols-[minmax(0,1fr)] gap-6" aria-busy="true">
      <Skeleton className="h-4 w-64" />
      <Skeleton className="h-10 w-96" />
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-28" />)}</div>
      <Skeleton className="h-32" />
      <Skeleton className="h-64" />
    </div>
  );
}

/** "pre_tool no-secrets" -> before the agent of the step; "post_step x" -> after the step.
 *  Audits written before the moment was recorded have only the name: say "during". */
export function hookMoment(head: string): { name: string; moment: string } {
  const [first, ...more] = head.split(" ");
  if (more.length > 0 && first === "pre_tool") return { name: more.join(" "), moment: "before the agent of step" };
  if (more.length > 0 && first === "post_step") return { name: more.join(" "), moment: "after step" };
  return { name: head, moment: "during step" };
}

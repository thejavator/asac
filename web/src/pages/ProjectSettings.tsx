import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Bot, Braces, ExternalLink, GitBranch, Globe, KeyRound, Pencil, Plus, Save, ShieldCheck, Wrench,
} from "lucide-react";
import { useState } from "react";
import { api, csrfHeader, unwrap, type Schema } from "../api/client";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { ConfirmButton } from "../components/app/ConfirmButton";
import { Field, FormActions } from "../components/app/Form";
import { Code, Crumbs, Empty, ErrorAlert, Fields, Page, PageHeader, TableCard } from "../components/app/Page";
import { StatusBadge } from "../components/StatusBadge";

const PROJECT_ROLES = ["owner", "product_owner", "qa", "developer", "reader"] as const;

function ConnectionsTab({
  pid,
  cfg,
}: {
  pid: string;
  cfg: Schema["ProjectConfigOut"];
}) {
  const [probe, setProbe] = useState<Record<string, { ok: boolean; text: string }>>({});
  const test = useMutation({
    mutationFn: async (key: string) => {
      const r = await unwrap(
        api.POST("/projects/{pid}/connections/test", {
          params: { path: { pid } },
          body: { key },
          headers: csrfHeader(),
        }),
      );
      setProbe((prev) => ({
        ...prev,
        [key]: { ok: r.ok, text: `${r.ok ? "Reachable" : "Not reachable"}: ${r.detail}` },
      }));
    },
  });

  const titles: Record<string, string> = {
    forge: "Forge (Git & PR/MR)",
    tracker: "Issue Tracker",
    wiki: "Wiki & Knowledge",
  };

  return (
    <div className="grid gap-6">
      <Card>
        <CardHeader>
          <CardTitle className="text-base">Project overview</CardTitle>
          <CardDescription>Manifest location, repository metadata and declared budgets.</CardDescription>
        </CardHeader>
        <CardContent>
          <Fields
            rows={[
              ["Project ID", <span key="id" className="font-mono text-xs">{cfg.id}</span>],
              ...(cfg.team ? [["Team", cfg.team] as [string, React.ReactNode]] : []),
              ...(cfg.repo
                ? [[
                    "Repository",
                    /^https?:\/\//.test(cfg.repo) ? (
                      <a key="repo" href={cfg.repo} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 font-mono text-xs underline-offset-4 hover:underline">
                        {cfg.repo} <ExternalLink className="size-3" />
                      </a>
                    ) : (
                      <span key="repo" className="font-mono text-xs">{cfg.repo}</span>
                    ),
                  ] as [string, React.ReactNode]]
                : []),
              ["Manifest", <span key="m" className="font-mono text-xs break-all">{cfg.manifest_path}</span>],
              ["Your roles", <span key="r" className="font-mono text-xs">{cfg.roles.join(", ") || "reader"}</span>],
            ]}
          />
        </CardContent>
      </Card>

      <div className="grid gap-4 md:grid-cols-3">
        {cfg.connections.map((c) => {
          const probeRes = c.probe_key ? probe[c.probe_key] : undefined;
          return (
            <Card key={c.kind} className="flex flex-col justify-between gap-3">
              <CardHeader className="pb-2">
                <div className="flex items-center justify-between gap-2">
                  <CardTitle className="flex items-center gap-2 text-base">
                    <Globe className="size-4 text-muted-foreground" />
                    {titles[c.kind] ?? c.kind}
                  </CardTitle>
                  <StatusBadge state={c.configured ? "ok" : "idle"}>
                    {c.configured ? "Configured" : "Not set"}
                  </StatusBadge>
                </div>
                <CardDescription className="font-mono text-xs">
                  {c.provider ?? "No provider configured"}
                </CardDescription>
              </CardHeader>
              <CardContent className="grid gap-2 text-xs">
                {c.target && (
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-muted-foreground">Target</span>
                    <span className="truncate font-mono font-medium">{c.target}</span>
                  </div>
                )}
                {c.url && (
                  <div className="flex items-center justify-between gap-2">
                    <span className="text-muted-foreground">URL</span>
                    {/^https?:\/\//.test(c.url) ? (
                      <a href={c.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-1 truncate font-mono underline-offset-4 hover:underline">
                        <span className="truncate">{c.url}</span>
                        <ExternalLink className="size-3 shrink-0" />
                      </a>
                    ) : (
                      <span className="truncate font-mono">{c.url}</span>
                    )}
                  </div>
                )}
                <div className="flex items-center justify-between gap-2">
                  <span className="text-muted-foreground">Credentials</span>
                  {c.secret_ref ? (
                    <Badge variant="secondary" className="font-mono text-[11px]">{c.secret_ref}</Badge>
                  ) : (
                    <span className="text-muted-foreground">None</span>
                  )}
                </div>
                {probeRes && (
                  <div role="status" className={probeRes.ok ? "mt-1 text-success" : "mt-1 text-destructive"}>
                    {probeRes.text}
                  </div>
                )}
                {c.probe_key && (
                  <div className="pt-2">
                    <Button
                      type="button"
                      size="sm"
                      variant="outline"
                      disabled={test.isPending}
                      onClick={() => test.mutate(c.probe_key!)}
                    >
                      Test connection
                    </Button>
                  </div>
                )}
              </CardContent>
            </Card>
          );
        })}
      </div>

      {Object.keys(cfg.budgets ?? {}).length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Declared budgets</CardTitle>
            <CardDescription>Limits declared in <Code>asac.yaml</Code> for this project.</CardDescription>
          </CardHeader>
          <CardContent>
            <pre className="overflow-auto rounded-lg border bg-muted/40 p-3 font-mono text-xs">
              {JSON.stringify(cfg.budgets, null, 2)}
            </pre>
          </CardContent>
        </Card>
      )}
    </div>
  );
}

function VariablesTab({ pid, canEdit }: { pid: string; canEdit: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["vars", pid],
    queryFn: () => unwrap(api.GET("/projects/{pid}/variables", { params: { path: { pid } } })),
  });
  const [key, setKey] = useState("");
  const [value, setValue] = useState("");
  const [probe, setProbe] = useState<Record<string, { ok: boolean; text: string }>>({});
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["vars", pid] });
    void qc.invalidateQueries({ queryKey: ["project-config", pid] });
  };
  const save = useMutation({
    mutationFn: () =>
      unwrap(
        api.PUT("/projects/{pid}/variables/{key}", {
          params: { path: { pid, key } },
          body: { value },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      setKey("");
      setValue("");
      refresh();
    },
  });
  const del = useMutation({
    mutationFn: async (k: string) => {
      const r = await api.DELETE("/projects/{pid}/variables/{key}", {
        params: { path: { pid, key: k } },
        headers: csrfHeader(),
      });
      if (!r.response.ok) throw new Error("Could not delete the variable");
    },
    onSuccess: refresh,
  });
  const test = useMutation({
    mutationFn: async (k: string) => {
      const r = await unwrap(
        api.POST("/projects/{pid}/connections/test", {
          params: { path: { pid } },
          body: { key: k },
          headers: csrfHeader(),
        }),
      );
      setProbe((prev) => ({ ...prev, [k]: { ok: r.ok, text: `${r.ok ? "Reachable" : "Not reachable"}: ${r.detail}` } }));
    },
  });
  const err = save.error ?? del.error ?? test.error;
  const isUrl = (v: string) => /^https?:\/\//.test(v);

  return (
    <div className="grid gap-6">
      {q.isError && <ErrorAlert title="Could not load variables">{q.error.message}</ErrorAlert>}
      {q.isPending && <Skeleton className="h-40" />}
      {q.data && (
        <TableCard
          title="Variables (asac.vars.yaml)"
          description="Secrets are never stored in clear text — secret keys only accept vault references like ${vault.forge/token}."
        >
          {q.data.length === 0 ? (
            <div className="p-6"><Empty>No variables configured yet.</Empty></div>
          ) : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">Key</TableHead>
                  <TableHead>Value</TableHead>
                  <TableHead>Kind</TableHead>
                  <TableHead className="pr-6 text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {q.data.map((v) => (
                  <TableRow key={v.key}>
                    <TableCell className="pl-6 font-mono text-xs font-medium">{v.key}</TableCell>
                    <TableCell className="max-w-sm font-mono text-xs break-all whitespace-normal">
                      {v.value}
                      {probe[v.key] && (
                        <div role="status" className={probe[v.key]!.ok ? "mt-1 text-success" : "mt-1 text-destructive"}>
                          {probe[v.key]!.text}
                        </div>
                      )}
                    </TableCell>
                    <TableCell>
                      {v.secret ? <StatusBadge state="stop">Vault ref</StatusBadge> : <StatusBadge state="idle">Plain</StatusBadge>}
                    </TableCell>
                    <TableCell className="pr-6 text-right whitespace-nowrap">
                      {!v.secret && isUrl(v.value) && (
                        <Button variant="outline" size="sm" disabled={test.isPending} onClick={() => test.mutate(v.key)}>
                          Test
                        </Button>
                      )}{" "}
                      {canEdit && (
                        <ConfirmButton
                          label="Delete"
                          title={`Delete ${v.key}?`}
                          description="The change is audited and cannot be undone from this page."
                          confirm="Delete variable"
                          disabled={del.isPending}
                          onConfirm={() => del.mutate(v.key)}
                        />
                      )}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          )}
        </TableCard>
      )}

      {canEdit ? (
        <Card>
          <CardHeader>
            <CardTitle className="text-base">Add or update a variable</CardTitle>
            <CardDescription>Owner or admin only. Every change is audited.</CardDescription>
          </CardHeader>
          <CardContent>
            <form className="grid gap-4" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
              <div className="grid gap-4 sm:grid-cols-[16rem_minmax(0,1fr)]">
                <Field id="cfg-vkey" label="Key"><Input id="cfg-vkey" required className="font-mono" value={key} onChange={(e) => setKey(e.target.value)} /></Field>
                <Field id="cfg-vval" label="Value"><Input id="cfg-vval" required maxLength={2000} className="font-mono" value={value} onChange={(e) => setValue(e.target.value)} /></Field>
              </div>
              {err && <ErrorAlert title="Could not save">{err.message}</ErrorAlert>}
              <FormActions><Button type="submit" disabled={save.isPending}><Save /> Save variable</Button></FormActions>
            </form>
          </CardContent>
        </Card>
      ) : (
        <Alert>
          <Braces />
          <AlertTitle>Read-only variables</AlertTitle>
          <AlertDescription>Only a project owner or organisation admin can modify <Code>asac.vars.yaml</Code>.</AlertDescription>
        </Alert>
      )}
    </div>
  );
}

function PipelineTab({ pid, cfg, go }: { pid: string; cfg: Schema["ProjectConfigOut"]; go: (to: string) => void }) {
  return (
    <div className="grid gap-6">
      <Card>
        <CardHeader className="flex flex-row flex-wrap items-start justify-between gap-3">
          <div>
            <CardTitle className="text-base">Pipelines</CardTitle>
            <CardDescription>Declared in <Code>asac.yaml</Code>.</CardDescription>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="outline" onClick={() => go(`/p/${pid}/pipeline`)}>
              <GitBranch className="size-3.5" /> View pipeline graph
            </Button>
            {cfg.can_edit_pipeline && (
              <Button size="sm" onClick={() => go(`/p/${pid}/pipeline/edit`)}>
                <Pencil className="size-3.5" /> Propose edit (PR)
              </Button>
            )}
          </div>
        </CardHeader>
        <CardContent className="flex flex-wrap gap-2">
          {cfg.pipelines.length === 0 ? (
            <Empty>No pipeline found in manifest.</Empty>
          ) : (
            cfg.pipelines.map((name) => (
              <Badge key={name} variant="secondary" className="px-3 py-1 font-mono text-xs">{name}</Badge>
            ))
          )}
        </CardContent>
      </Card>

      <TableCard title="Agents & mounted skills" description="Agents declared in this project's manifest.">
        {cfg.agents.length === 0 ? (
          <div className="p-6"><Empty>No agent declared.</Empty></div>
        ) : (
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="pl-6">Agent</TableHead>
                <TableHead>Harness</TableHead>
                <TableHead>Skill</TableHead>
                <TableHead className="pr-6">Tools / MCP</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {cfg.agents.map((ag) => (
                <TableRow key={ag.name}>
                  <TableCell className="pl-6 font-medium">
                    <span className="inline-flex items-center gap-1.5">
                      <Bot className="size-3.5 text-muted-foreground" />
                      {ag.name}
                    </span>
                  </TableCell>
                  <TableCell className="font-mono text-xs">{ag.harness}</TableCell>
                  <TableCell className="font-mono text-xs">{ag.skill}</TableCell>
                  <TableCell className="pr-6 font-mono text-xs text-muted-foreground">
                    {ag.tools.length > 0 ? ag.tools.join(", ") : "—"}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        )}
      </TableCard>
    </div>
  );
}

function GovernanceAccessTab({ pid, canEditAccess }: { pid: string; canEditAccess: boolean }) {
  const qc = useQueryClient();
  const gov = useQuery({
    queryKey: ["project-governance", pid],
    queryFn: () => unwrap(api.GET("/projects/{pid}/governance", { params: { path: { pid } } })),
  });
  const mappings = useQuery({
    enabled: canEditAccess,
    queryKey: ["mappings", pid],
    queryFn: () => unwrap(api.GET("/projects/{pid}/mappings", { params: { path: { pid } } })),
  });

  const [fourEyes, setFourEyes] = useState<boolean | null>(null);
  const [maxDiff, setMaxDiff] = useState<string | null>(null);
  const [extraPaths, setExtraPaths] = useState<string | null>(null);

  const saveGov = useMutation({
    mutationFn: () => {
      const p = gov.data!.profile;
      const pathsRaw = extraPaths ?? (p.extra_sensitive_paths ?? []).join(", ");
      const diffRaw = maxDiff ?? (p.max_auto_diff_lines != null ? String(p.max_auto_diff_lines) : "");
      return unwrap(
        api.PUT("/projects/{pid}/governance", {
          params: { path: { pid } },
          body: {
            modes: p.modes,
            four_eyes: fourEyes ?? p.four_eyes,
            max_auto_diff_lines: diffRaw.trim() ? Number(diffRaw) : null,
            extra_sensitive_paths: pathsRaw.split(",").map((s) => s.trim()).filter(Boolean),
          },
          headers: csrfHeader(),
        }),
      );
    },
    onSuccess: () => {
      setFourEyes(null);
      setMaxDiff(null);
      setExtraPaths(null);
      void qc.invalidateQueries({ queryKey: ["project-governance", pid] });
    },
  });

  const [claim, setClaim] = useState("");
  const [role, setRole] = useState<(typeof PROJECT_ROLES)[number]>("reader");
  const addMapping = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/projects/{pid}/mappings", {
          params: { path: { pid } },
          body: { claim, role },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      setClaim("");
      void qc.invalidateQueries({ queryKey: ["mappings", pid] });
    },
  });
  const removeMapping = useMutation({
    mutationFn: async (m: { claim: string; role: string }) => {
      const r = await api.DELETE("/projects/{pid}/mappings/{claim}/{role}", {
        params: { path: { pid, claim: m.claim, role: m.role } },
        headers: csrfHeader(),
      });
      if (!r.response.ok) throw new Error("Could not remove the mapping");
    },
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["mappings", pid] }),
  });

  return (
    <div className="grid gap-6">
      {gov.isError && <ErrorAlert title="Could not load governance profile">{gov.error.message}</ErrorAlert>}
      {gov.isPending && <Skeleton className="h-44" />}
      {gov.data && (
        <>
          <TableCard
            title="Effective gate policy (Org Floor + Project Profile)"
            description="Organisation floor rules cannot be weakened by a project profile (G11)."
          >
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">Transition</TableHead>
                  <TableHead>Effective mode</TableHead>
                  <TableHead>Four eyes</TableHead>
                  <TableHead className="pr-6">Reasons</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {gov.data.effective.map((e) => (
                  <TableRow key={e.transition}>
                    <TableCell className="pl-6 font-mono text-xs font-medium">{e.transition}</TableCell>
                    <TableCell>
                      <StatusBadge state={e.mode === "approval_required" ? "wait" : e.mode === "auto" ? "ok" : "idle"}>
                        {e.mode}
                      </StatusBadge>
                    </TableCell>
                    <TableCell>{e.four_eyes ? <Badge variant="secondary">Required</Badge> : <span className="text-xs text-muted-foreground">No</span>}</TableCell>
                    <TableCell className="pr-6 text-xs text-muted-foreground">{e.reasons.join("; ") || "default"}</TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </TableCard>

          {canEditAccess && (
            <Card>
              <CardHeader>
                <CardTitle className="text-base">Project governance overrides</CardTitle>
                <CardDescription>
                  Org floor max auto diff: <b>{gov.data.floor.max_auto_diff_lines}</b> lines · Org four-eyes default:{" "}
                  <b>{gov.data.floor.four_eyes_default ? "on" : "off"}</b>.
                </CardDescription>
              </CardHeader>
              <CardContent>
                <form className="grid gap-4" onSubmit={(e) => { e.preventDefault(); saveGov.mutate(); }}>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field id="gov-diff" label="Max auto-approved diff lines" hint={`Must be ≤ ${gov.data.floor.max_auto_diff_lines}.`}>
                      <Input
                        id="gov-diff"
                        type="number"
                        min={1}
                        max={gov.data.floor.max_auto_diff_lines}
                        value={maxDiff ?? (gov.data.profile.max_auto_diff_lines != null ? String(gov.data.profile.max_auto_diff_lines) : "")}
                        onChange={(e) => setMaxDiff(e.target.value)}
                      />
                    </Field>
                    <Field id="gov-paths" label="Extra sensitive paths" hint="Comma-separated glob patterns.">
                      <Input
                        id="gov-paths"
                        className="font-mono"
                        value={extraPaths ?? (gov.data.profile.extra_sensitive_paths ?? []).join(", ")}
                        onChange={(e) => setExtraPaths(e.target.value)}
                      />
                    </Field>
                  </div>
                  <label className="flex items-center gap-2 text-sm">
                    <Checkbox
                      checked={fourEyes ?? (gov.data.profile.four_eyes ?? gov.data.floor.four_eyes_default)}
                      onCheckedChange={(v) => setFourEyes(v === true)}
                    />
                    Require four-eyes approval on this project
                  </label>
                  {saveGov.error && <ErrorAlert title="Could not update governance">{saveGov.error.message}</ErrorAlert>}
                  <FormActions>
                    <Button type="submit" disabled={saveGov.isPending}><Save /> Save governance profile</Button>
                  </FormActions>
                </form>
              </CardContent>
            </Card>
          )}
        </>
      )}

      {canEditAccess ? (
        <>
          {mappings.data && (
            <TableCard title="Role mappings (OIDC groups)" description="Which IdP groups receive which role in this project.">
              {mappings.data.length === 0 ? (
                <div className="p-6"><Empty>No group mapping yet.</Empty></div>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead className="pl-6">Group</TableHead>
                      <TableHead>Role</TableHead>
                      <TableHead className="pr-6 text-right">Actions</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {mappings.data.map((m) => (
                      <TableRow key={`${m.claim}/${m.role}`}>
                        <TableCell className="pl-6 font-mono text-xs">{m.claim}</TableCell>
                        <TableCell><Badge variant="secondary">{m.role}</Badge></TableCell>
                        <TableCell className="pr-6 text-right">
                          <ConfirmButton
                            label="Remove"
                            title={`Remove ${m.role} from ${m.claim}?`}
                            description="People in this group lose this role in the project. The change is audited."
                            confirm="Remove role"
                            disabled={removeMapping.isPending}
                            onConfirm={() => removeMapping.mutate(m)}
                          />
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </TableCard>
          )}
          <Card>
            <CardHeader>
              <CardTitle className="text-base">Add role mapping</CardTitle>
              <CardDescription>Project owner or organisation admin only. Audited.</CardDescription>
            </CardHeader>
            <CardContent>
              <form className="grid gap-4" onSubmit={(e) => { e.preventDefault(); addMapping.mutate(); }}>
                <div className="grid gap-4 sm:grid-cols-[minmax(0,1fr)_14rem]">
                  <Field id="cfg-claim" label="IdP group name">
                    <Input id="cfg-claim" required className="font-mono" value={claim} onChange={(e) => setClaim(e.target.value)} />
                  </Field>
                  <Field id="cfg-role" label="Role">
                    <Select value={role} onValueChange={(v) => setRole(v as typeof role)}>
                      <SelectTrigger id="cfg-role" className="w-full"><SelectValue /></SelectTrigger>
                      <SelectContent>{PROJECT_ROLES.map((r) => <SelectItem key={r} value={r}>{r}</SelectItem>)}</SelectContent>
                    </Select>
                  </Field>
                </div>
                {(addMapping.error ?? removeMapping.error) && (
                  <ErrorAlert title="Could not update access">{(addMapping.error ?? removeMapping.error)!.message}</ErrorAlert>
                )}
                <FormActions><Button type="submit" disabled={addMapping.isPending}><Plus /> Add role</Button></FormActions>
              </form>
            </CardContent>
          </Card>
        </>
      ) : (
        <Alert>
          <KeyRound />
          <AlertTitle>Read-only governance & access</AlertTitle>
          <AlertDescription>Only a project owner or organisation admin can change governance profiles and role mappings.</AlertDescription>
        </Alert>
      )}
    </div>
  );
}

export function ProjectSettingsPage({
  pid,
  initialTab = "connections",
  go,
}: {
  pid: string;
  initialTab?: "connections" | "variables" | "pipeline" | "governance";
  go: (to: string) => void;
}) {
  const [tab, setTab] = useState(initialTab);
  const q = useQuery({
    queryKey: ["project-config", pid],
    queryFn: () => unwrap(api.GET("/projects/{pid}/config", { params: { path: { pid } } })),
  });

  return (
    <Page wide>
      <Crumbs go={go} items={[{ label: "Projects", to: "/" }, { label: q.data?.name ?? pid, to: `/p/${pid}/runs` }, { label: "Config" }]} />
      <PageHeader
        title={q.data ? `${q.data.name} — Configuration` : "Project configuration"}
        description="Repository URLs, integrations, variables, pipeline summary and governance profile in one place."
        badge={q.data && <Badge variant="outline" className="font-mono text-xs">{q.data.id}</Badge>}
      />

      {q.isError && <ErrorAlert title="Could not load project configuration">{q.error.message}</ErrorAlert>}
      {q.isPending && <Skeleton className="h-72" />}

      {q.data && (
        <Tabs value={tab} onValueChange={(v) => setTab(v as typeof tab)} className="gap-5">
          <TabsList className="h-auto min-h-11 w-full flex-wrap justify-start sm:w-fit">
            <TabsTrigger value="connections" className="gap-1.5 px-3"><Globe className="size-3.5" /> URLs & Connections</TabsTrigger>
            <TabsTrigger value="variables" className="gap-1.5 px-3"><Braces className="size-3.5" /> Variables</TabsTrigger>
            <TabsTrigger value="pipeline" className="gap-1.5 px-3"><Wrench className="size-3.5" /> Pipeline & Agents</TabsTrigger>
            <TabsTrigger value="governance" className="gap-1.5 px-3"><ShieldCheck className="size-3.5" /> Governance & Access</TabsTrigger>
          </TabsList>

          <TabsContent value="connections"><ConnectionsTab pid={pid} cfg={q.data} /></TabsContent>
          <TabsContent value="variables"><VariablesTab pid={pid} canEdit={q.data.can_edit_vars} /></TabsContent>
          <TabsContent value="pipeline"><PipelineTab pid={pid} cfg={q.data} go={go} /></TabsContent>
          <TabsContent value="governance"><GovernanceAccessTab pid={pid} canEditAccess={q.data.can_edit_access} /></TabsContent>
        </Tabs>
      )}
    </Page>
  );
}

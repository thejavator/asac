import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Archive, Bot, Cpu, KeyRound, Lock, Package, Pencil, Plug, Plus, RotateCcw, Save, ScrollText, ShieldCheck, Trash2, Users, X } from "lucide-react";
import { useState } from "react";
import { api, csrfHeader, unwrap } from "../api/client";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Checkbox } from "@/components/ui/checkbox";
import { Input } from "@/components/ui/input";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Field, FormActions } from "../components/app/Form";
import { Crumbs, Empty, ErrorAlert, Page, PageHeader, TableCard } from "../components/app/Page";
import { Link } from "../components/Link";
import { StatusBadge } from "../components/StatusBadge";

type ProjectForm = { id: string; name: string; manifest: string; team: string; repo: string; access: string };
const EMPTY: ProjectForm = { id: "", name: "", manifest: "", team: "", repo: "", access: "" };
const listFromCsv = (text: string) => text.split(",").map((g) => g.trim()).filter(Boolean);

function ProjectsAdmin() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["admin-projects"], queryFn: () => unwrap(api.GET("/admin/projects")) });
  const [form, setForm] = useState<ProjectForm>(EMPTY);
  const [editing, setEditing] = useState<string | null>(null);
  const refresh = () => {
    void qc.invalidateQueries({ queryKey: ["admin-projects"] });
    void qc.invalidateQueries({ queryKey: ["admin-events"] });
    void qc.invalidateQueries({ queryKey: ["projects"] });
    void qc.invalidateQueries({ queryKey: ["workspace-summary"] });
  };
  const save = useMutation({
    mutationFn: () => {
      const body = { name: form.name, manifest: form.manifest, team: form.team || null, repo: form.repo || null, access: listFromCsv(form.access) };
      return editing
        ? unwrap(api.PUT("/admin/projects/{pid}", { params: { path: { pid: editing } }, body, headers: csrfHeader() }))
        : unwrap(api.POST("/admin/projects", { body: { id: form.id, ...body }, headers: csrfHeader() }));
    },
    onSuccess: () => { setForm(EMPTY); setEditing(null); refresh(); },
  });
  const archive = useMutation({
    mutationFn: async (p: { id: string; archived: boolean }) => {
      const path = p.archived ? "/admin/projects/{pid}/restore" : "/admin/projects/{pid}/archive";
      const r = await api.POST(path, { params: { path: { pid: p.id } }, headers: csrfHeader() });
      if (!r.response.ok) throw new Error("Could not change the project");
    },
    onSuccess: refresh,
  });
  const set = (k: keyof ProjectForm) => (e: { target: { value: string } }) => setForm({ ...form, [k]: e.target.value });
  const err = save.error ?? archive.error;
  return (
    <section aria-labelledby="proj-h" className="grid gap-6">
      {q.isError && <ErrorAlert title="Could not load projects">{q.error.message}</ErrorAlert>}
      {q.isPending && <Skeleton className="h-40" />}
      {q.data && (
        <TableCard title={<span id="proj-h">Registered projects</span>} description={`${q.data.length} project${q.data.length === 1 ? "" : "s"}`}>
          {q.data.length === 0 ? <div className="p-6"><Empty>No project yet. Create the first one below.</Empty></div> : (
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="pl-6">Project</TableHead><TableHead className="hidden md:table-cell">Manifest</TableHead>
                  <TableHead>Groups that see it</TableHead><TableHead>Status</TableHead><TableHead className="pr-6 text-right">Actions</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {q.data.map((p) => (
                  <TableRow key={p.id}>
                    <TableCell className="pl-6">
                      <div className="font-medium">{p.name}</div>
                      <div className="font-mono text-xs text-muted-foreground">{p.id}</div>
                    </TableCell>
                    <TableCell className="hidden font-mono text-xs md:table-cell">{p.manifest}</TableCell>
                    <TableCell className="font-mono text-xs">{p.access.join(", ") || "everyone signed in"}</TableCell>
                    <TableCell>{p.archived ? <StatusBadge state="idle">Archived</StatusBadge> : <StatusBadge state="ok">Active</StatusBadge>}</TableCell>
                    <TableCell className="pr-6 text-right whitespace-nowrap">
                      <Button variant="outline" size="sm" onClick={() => { setEditing(p.id); setForm({ id: p.id, name: p.name, manifest: p.manifest, team: p.team ?? "", repo: p.repo ?? "", access: p.access.join(", ") }); }}>
                        <Pencil /> Edit
                      </Button>{" "}
                      <Button variant="ghost" size="sm" disabled={archive.isPending} onClick={() => archive.mutate(p)}>
                        {p.archived ? <><RotateCcw /> Restore</> : <><Archive /> Archive</>}
                      </Button>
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
          <CardTitle>{editing ? `Edit ${editing}` : "Register a project"}</CardTitle>
          <CardDescription>Every project change is recorded in the admin audit trail.</CardDescription>
        </CardHeader>
        <CardContent>
          <form aria-label={editing ? "Edit project" : "Create project"} className="grid gap-4" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
            <div className="grid gap-4 sm:grid-cols-2">
              {!editing && (
                <Field id="p-id" label="Identifier" hint="Lower case, digits and dashes.">
                  <Input id="p-id" required pattern="[a-z][a-z0-9\-]{0,40}" className="font-mono" value={form.id} onChange={set("id")} />
                </Field>
              )}
              <Field id="p-name" label="Name"><Input id="p-name" required value={form.name} onChange={set("name")} /></Field>
              <Field id="p-manifest" label="Path of asac.yaml on the portal server" className="sm:col-span-2">
                <Input id="p-manifest" required className="font-mono" value={form.manifest} onChange={set("manifest")} />
              </Field>
              <Field id="p-team" label="Team"><Input id="p-team" value={form.team} onChange={set("team")} /></Field>
              <Field id="p-repo" label="Repository URL"><Input id="p-repo" value={form.repo} onChange={set("repo")} /></Field>
              <Field id="p-access" label="Groups that can see it" className="sm:col-span-2"
                hint="Comma separated. Empty means everyone signed in.">
                <Input id="p-access" value={form.access} onChange={set("access")} />
              </Field>
            </div>
            {err && <ErrorAlert title="Could not save">{err.message}</ErrorAlert>}
            <FormActions>
              <Button type="submit" disabled={save.isPending}>{editing ? <><Save /> Save changes</> : <><Plus /> Create project</>}</Button>
              {editing && <Button type="button" variant="ghost" onClick={() => { setEditing(null); setForm(EMPTY); }}><X /> Cancel</Button>}
            </FormActions>
          </form>
        </CardContent>
      </Card>
    </section>
  );
}

function OrganizationAdmin() {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["admin-org"], queryFn: () => unwrap(api.GET("/admin/organization")) });
  const [name, setName] = useState<string | null>(null);
  const [roles, setRoles] = useState<string | null>(null);
  const save = useMutation({
    mutationFn: () => unwrap(api.PUT("/admin/organization", {
      body: { name: name ?? q.data?.name ?? "", org_roles: listFromCsv(roles ?? q.data?.org_roles?.join(",") ?? "") }, headers: csrfHeader(),
    })),
    onSuccess: () => { setName(null); setRoles(null); void qc.invalidateQueries(); },
  });
  if (!q.data) return null;
  return (
    <Card aria-labelledby="org-h">
      <CardHeader>
        <CardTitle id="org-h">Organisation</CardTitle>
        <CardDescription>Global display name and IdP groups that can see every project.</CardDescription>
      </CardHeader>
      <CardContent>
        <form aria-label="Organisation" className="grid gap-4" onSubmit={(e) => { e.preventDefault(); save.mutate(); }}>
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="o-name" label="Name"><Input id="o-name" required value={name ?? q.data.name} onChange={(e) => setName(e.target.value)} /></Field>
            <Field id="o-roles" label="Groups that see every project" hint="Comma separated.">
              <Input id="o-roles" value={roles ?? (q.data.org_roles ?? []).join(", ")} onChange={(e) => setRoles(e.target.value)} />
            </Field>
          </div>
          {save.error && <ErrorAlert title="Could not save">{save.error.message}</ErrorAlert>}
          <FormActions><Button type="submit" disabled={save.isPending}><Save /> Save organisation</Button></FormActions>
        </form>
      </CardContent>
    </Card>
  );
}

function GovernanceFloorTab({ isAdmin }: { isAdmin: boolean }) {
  const qc = useQueryClient();
  const q = useQuery({ queryKey: ["org-floor"], queryFn: () => unwrap(api.GET("/governance/floor")) });
  const [mandatory, setMandatory] = useState<string | null>(null);
  const [sensitive, setSensitive] = useState<string | null>(null);
  const [maxDiff, setMaxDiff] = useState<string | null>(null);
  const [ttl, setTtl] = useState<string | null>(null);
  const [fourEyes, setFourEyes] = useState<boolean | null>(null);

  const save = useMutation({
    mutationFn: () => {
      const cur = q.data!;
      const body = {
        tenant_id: cur.tenant_id ?? "default",
        mandatory_gates: listFromCsv(mandatory ?? (cur.mandatory_gates ?? []).join(", ")),
        sensitive_paths: listFromCsv(sensitive ?? (cur.sensitive_paths ?? []).join(", ")),
        max_auto_diff_lines: Number(maxDiff ?? cur.max_auto_diff_lines ?? 400),
        four_eyes_default: fourEyes ?? cur.four_eyes_default ?? false,
        approval_ttl_seconds: Number(ttl ?? cur.approval_ttl_seconds ?? 86400),
      };
      return unwrap(api.PUT("/governance/floor", { body, headers: csrfHeader() }));
    },
    onSuccess: () => {
      setMandatory(null);
      setSensitive(null);
      setMaxDiff(null);
      setTtl(null);
      setFourEyes(null);
      void qc.invalidateQueries({ queryKey: ["org-floor"] });
      void qc.invalidateQueries({ queryKey: ["admin-events"] });
    },
  });

  if (q.isPending) return <Skeleton className="h-56" />;
  if (q.isError) return <ErrorAlert title="Could not load governance floor">{q.error.message}</ErrorAlert>;
  const floor = q.data;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Organisation Governance Floor (G11)</CardTitle>
        <CardDescription>
          Hard minimum controls enforced across every project. Projects can tighten these rules, never relax them.
        </CardDescription>
      </CardHeader>
      <CardContent>
        <form
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            if (isAdmin) save.mutate();
          }}
        >
          <div className="grid gap-4 sm:grid-cols-2">
            <Field id="gf-mandatory" label="Mandatory human gates" hint="Comma-separated transitions (e.g. pr_merge, spec).">
              <Input
                id="gf-mandatory"
                className="font-mono"
                disabled={!isAdmin}
                value={mandatory ?? (floor.mandatory_gates ?? []).join(", ")}
                onChange={(e) => setMandatory(e.target.value)}
              />
            </Field>
            <Field id="gf-sensitive" label="Sensitive path patterns" hint="Paths that always require human review.">
              <Input
                id="gf-sensitive"
                className="font-mono"
                disabled={!isAdmin}
                value={sensitive ?? (floor.sensitive_paths ?? []).join(", ")}
                onChange={(e) => setSensitive(e.target.value)}
              />
            </Field>
            <Field id="gf-diff" label="Max auto-approved diff lines">
              <Input
                id="gf-diff"
                type="number"
                min={0}
                disabled={!isAdmin}
                value={maxDiff ?? String(floor.max_auto_diff_lines ?? 400)}
                onChange={(e) => setMaxDiff(e.target.value)}
              />
            </Field>
            <Field id="gf-ttl" label="Approval TTL (seconds)" hint="After expiry, gates become stale and require re-signing.">
              <Input
                id="gf-ttl"
                type="number"
                min={60}
                disabled={!isAdmin}
                value={ttl ?? String(floor.approval_ttl_seconds ?? 86400)}
                onChange={(e) => setTtl(e.target.value)}
              />
            </Field>
          </div>
          <label className="flex items-center gap-2 text-sm">
            <Checkbox
              disabled={!isAdmin}
              checked={fourEyes ?? floor.four_eyes_default ?? false}
              onCheckedChange={(v) => setFourEyes(v === true)}
            />
            Require four-eyes approval by default across all projects
          </label>
          {save.error && <ErrorAlert title="Could not update governance floor">{save.error.message}</ErrorAlert>}
          {isAdmin && (
            <FormActions>
              <Button type="submit" disabled={save.isPending}>
                <Save /> Save governance floor
              </Button>
            </FormActions>
          )}
        </form>
      </CardContent>
    </Card>
  );
}

export function AdminPage({ isAdmin, go }: { isAdmin: boolean; go: (to: string) => void }) {
  const summary = useQuery({ queryKey: ["workspace-summary"], queryFn: () => unwrap(api.GET("/workspace/summary")) });
  const users = useQuery({ enabled: isAdmin, queryKey: ["admin-users"], queryFn: () => unwrap(api.GET("/admin/users")) });
  const events = useQuery({ enabled: isAdmin, queryKey: ["admin-events"], queryFn: () => unwrap(api.GET("/admin/events")) });
  const projects = useQuery({ enabled: !isAdmin, queryKey: ["projects"], queryFn: () => unwrap(api.GET("/projects")) });

  return (
    <Page wide>
      <Crumbs go={go} items={[{ label: "Projects", to: "/" }, { label: "Administration" }]} />
      <PageHeader
        title="Workspace Administration"
        description="Members, projects, integrations, agents, vault references, governance floor, and audit events."
        badge={isAdmin ? <StatusBadge state="ok">Admin</StatusBadge> : <Badge variant="outline">Read only</Badge>}
      />

      {!isAdmin && (
        <Alert>
          <Lock />
          <AlertTitle>Read-only mode</AlertTitle>
          <AlertDescription>
            Only organisation Admins can modify workspace settings. You are viewing the configuration for projects in your scope.
          </AlertDescription>
        </Alert>
      )}

      {summary.isError && <ErrorAlert title="Could not load workspace summary">{summary.error.message}</ErrorAlert>}

      <Tabs defaultValue="members" className="gap-4">
        <TabsList className="h-auto w-full flex-wrap justify-start sm:w-fit">
          <TabsTrigger value="members" className="gap-1.5"><Users className="size-3.5" /> Members & Roles</TabsTrigger>
          <TabsTrigger value="projects" className="gap-1.5">Projects</TabsTrigger>
          <TabsTrigger value="integrations" className="gap-1.5"><Plug className="size-3.5" /> Integrations</TabsTrigger>
          <TabsTrigger value="agents" className="gap-1.5"><Bot className="size-3.5" /> Agents</TabsTrigger>
          <TabsTrigger value="routing" className="gap-1.5"><Cpu className="size-3.5" /> Routing (L4)</TabsTrigger>
          <TabsTrigger value="skills" className="gap-1.5"><Package className="size-3.5" /> Skills (L8)</TabsTrigger>
          <TabsTrigger value="secrets" className="gap-1.5"><KeyRound className="size-3.5" /> Secrets</TabsTrigger>
          <TabsTrigger value="governance" className="gap-1.5"><ShieldCheck className="size-3.5" /> Governance Floor</TabsTrigger>
          <TabsTrigger value="events" className="gap-1.5"><ScrollText className="size-3.5" /> Audit & Events</TabsTrigger>
        </TabsList>

        <TabsContent value="members" className="grid gap-6">
          {isAdmin ? (
            <>
              <OrganizationAdmin />
              {users.isError && <ErrorAlert title="Could not load people">{users.error.message}</ErrorAlert>}
              {users.data && (
                <TableCard title="People" description="Everyone who has signed in, and the IdP groups they came with.">
                  {users.data.length === 0 ? <div className="p-6"><Empty>Nobody has signed in yet.</Empty></div> : (
                    <Table>
                      <TableHeader><TableRow><TableHead className="pl-6">Name</TableHead><TableHead className="hidden md:table-cell">Subject</TableHead><TableHead>Groups</TableHead><TableHead className="hidden pr-6 md:table-cell">Last sign-in</TableHead></TableRow></TableHeader>
                      <TableBody>
                        {users.data.map((u) => (
                          <TableRow key={u.subject}>
                            <TableCell className="pl-6 font-medium">{u.name}</TableCell>
                            <TableCell className="hidden font-mono text-xs md:table-cell">{u.subject}</TableCell>
                            <TableCell className="font-mono text-xs">{u.claims.join(", ") || "none"}</TableCell>
                            <TableCell className="hidden pr-6 font-mono text-xs text-muted-foreground md:table-cell">{u.last_login}</TableCell>
                          </TableRow>
                        ))}
                      </TableBody>
                    </Table>
                  )}
                </TableCard>
              )}
            </>
          ) : (
            <Card>
              <CardHeader>
                <CardTitle>{summary.data?.organization ?? "Organisation"}</CardTitle>
                <CardDescription>Organisation directory details are visible to Admins.</CardDescription>
              </CardHeader>
              <CardContent className="text-sm text-muted-foreground">
                Global groups: <span className="font-mono text-foreground">{summary.data?.org_roles.join(", ") || "none"}</span> ·{" "}
                Visible projects: <span className="font-medium text-foreground">{summary.data?.projects_count ?? 0}</span>
              </CardContent>
            </Card>
          )}
        </TabsContent>

        <TabsContent value="projects" className="grid gap-6">
          {isAdmin ? (
            <ProjectsAdmin />
          ) : (
            <TableCard title="Projects in your scope" description="Only Admins can register or archive projects.">
              {!projects.data || projects.data.length === 0 ? (
                <div className="p-6"><Empty>No projects visible.</Empty></div>
              ) : (
                <Table>
                  <TableHeader>
                    <TableRow>
                      <TableHead className="pl-6">Project</TableHead>
                      <TableHead>Roles</TableHead>
                      <TableHead className="pr-6 text-right">Settings</TableHead>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {projects.data.map((p) => (
                      <TableRow key={p.id}>
                        <TableCell className="pl-6 font-medium">{p.name}</TableCell>
                        <TableCell className="font-mono text-xs">{p.roles.join(", ") || "reader"}</TableCell>
                        <TableCell className="pr-6 text-right">
                          <Button asChild size="sm" variant="outline"><Link to={`/p/${p.id}/settings`} go={go}>Open</Link></Button>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </TableCard>
          )}
        </TabsContent>

        <TabsContent value="integrations">
          <TableCard title="Project integrations" description="Forge, issue tracker, and wiki connections across your visible projects.">
            {!summary.data || summary.data.integrations.length === 0 ? (
              <div className="p-6"><Empty>No projects visible.</Empty></div>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">Project</TableHead>
                    <TableHead>Kind</TableHead>
                    <TableHead>Provider</TableHead>
                    <TableHead>Target / URL</TableHead>
                    <TableHead>Status</TableHead>
                    <TableHead className="pr-6 text-right">Configure</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {summary.data.integrations.map((it) => (
                    <TableRow key={`${it.project_id}-${it.kind}`}>
                      <TableCell className="pl-6 font-medium">{it.project_name}</TableCell>
                      <TableCell className="capitalize">{it.kind}</TableCell>
                      <TableCell className="font-mono text-xs">{it.provider ?? "—"}</TableCell>
                      <TableCell className="max-w-xs truncate font-mono text-xs text-muted-foreground">{it.target ?? it.url ?? "—"}</TableCell>
                      <TableCell>{it.configured ? <StatusBadge state="ok">Connected</StatusBadge> : <StatusBadge state="idle">Not set</StatusBadge>}</TableCell>
                      <TableCell className="pr-6 text-right">
                        <Button asChild size="sm" variant="outline"><Link to={`/p/${it.project_id}/settings`} go={go}>Settings</Link></Button>
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </TableCard>
        </TabsContent>

        <TabsContent value="agents">
          <TableCard title="Configured agents & harnesses" description="Agents declared in each project's asac.yaml manifest.">
            {!summary.data || summary.data.agents.length === 0 ? (
              <div className="p-6"><Empty>No agents declared across visible projects.</Empty></div>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">Project</TableHead>
                    <TableHead>Agent</TableHead>
                    <TableHead>Harness</TableHead>
                    <TableHead>Skill</TableHead>
                    <TableHead className="pr-6">Tools</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {summary.data.agents.map((a) => (
                    <TableRow key={`${a.project_id}-${a.agent}`}>
                      <TableCell className="pl-6 font-medium">{a.project_name}</TableCell>
                      <TableCell className="font-mono text-xs font-medium">{a.agent}</TableCell>
                      <TableCell className="font-mono text-xs">{a.harness}</TableCell>
                      <TableCell className="font-mono text-xs">{a.skill}</TableCell>
                      <TableCell className="pr-6 font-mono text-xs text-muted-foreground">{(a.tools ?? []).join(", ") || "—"}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </TableCard>
        </TabsContent>

        <TabsContent value="routing">
          <RoutingAdminTab projects={projects.data ?? []} isAdmin={isAdmin} />
        </TabsContent>

        <TabsContent value="skills">
          <SkillsCatalogTab />
        </TabsContent>

        <TabsContent value="secrets">
          <TableCard title="Vault secret references" description="Secret keys always stay in the external vault — only ${vault.*} references are shown here.">
            {!summary.data || summary.data.vault_refs.length === 0 ? (
              <div className="p-6"><Empty>No vault references configured yet.</Empty></div>
            ) : (
              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHead className="pl-6">Project</TableHead>
                    <TableHead>Variable key</TableHead>
                    <TableHead className="pr-6">Vault reference</TableHead>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {summary.data.vault_refs.map((v) => (
                    <TableRow key={`${v.project_id}-${v.key}`}>
                      <TableCell className="pl-6 font-medium">{v.project_name}</TableCell>
                      <TableCell className="font-mono text-xs font-medium">{v.key}</TableCell>
                      <TableCell className="pr-6 font-mono text-xs text-muted-foreground">{v.reference}</TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            )}
          </TableCard>
        </TabsContent>

        <TabsContent value="governance">
          <GovernanceFloorTab isAdmin={isAdmin} />
        </TabsContent>

        <TabsContent value="events">
          {!isAdmin ? (
            <Empty>Workspace administration event logs are restricted to organisation Admins.</Empty>
          ) : events.isPending ? (
            <Skeleton className="h-40" />
          ) : events.data && (
            <TableCard title="Administration audit trail" description="Every change to projects, organisation, governance floor, and role mappings, newest first.">
              {events.data.length === 0 ? <div className="p-6"><Empty>No change yet.</Empty></div> : (
                <Table>
                  <TableHeader><TableRow><TableHead className="hidden pl-6 md:table-cell">When</TableHead><TableHead>Who</TableHead><TableHead>Action</TableHead><TableHead className="pr-6">Detail</TableHead></TableRow></TableHeader>
                  <TableBody>
                    {events.data.map((e) => (
                      <TableRow key={e.seq}>
                        <TableCell className="hidden pl-6 font-mono text-xs text-muted-foreground md:table-cell">{e.at}</TableCell>
                        <TableCell>{e.actor}</TableCell>
                        <TableCell className="font-mono text-xs">{e.action}</TableCell>
                        <TableCell className="max-w-md pr-6 whitespace-normal break-words">{e.detail}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </TableCard>
          )}
        </TabsContent>
      </Tabs>
    </Page>
  );
}

type RoutingRuleDraft = { step: string; provider: string; model: string; base_url: string };

function RoutingAdminTab({
  projects,
  isAdmin,
}: {
  projects: Array<{ id: string; name: string }>;
  isAdmin: boolean;
}) {
  const qc = useQueryClient();
  const [selectedPid, setSelectedPid] = useState<string>(projects[0]?.id ?? "");
  const pid = selectedPid || projects[0]?.id || "";
  const q = useQuery({
    enabled: Boolean(pid),
    queryKey: ["project-routing", pid],
    queryFn: () => unwrap(api.GET("/projects/{pid}/routing", { params: { path: { pid } } })),
  });
  const [criticDistinct, setCriticDistinct] = useState<"none" | "provider" | "model" | null>(null);
  const [proxyUrl, setProxyUrl] = useState<string | null>(null);
  const [rules, setRules] = useState<RoutingRuleDraft[] | null>(null);
  const [newRule, setNewRule] = useState<RoutingRuleDraft>({ step: "review", provider: "anthropic", model: "claude-sonnet-4-6", base_url: "" });

  const currentCritic = criticDistinct ?? q.data?.critic_distinct ?? "none";
  const currentProxy = proxyUrl ?? q.data?.llm_proxy_url ?? "";
  const currentRules: RoutingRuleDraft[] =
    rules ??
    (q.data?.rules ?? []).map((r) => ({
      step: r.step,
      provider: r.provider,
      model: r.model,
      base_url: r.base_url ?? "",
    }));

  const save = useMutation({
    mutationFn: () =>
      unwrap(
        api.PUT("/projects/{pid}/routing", {
          params: { path: { pid } },
          body: {
            project_id: pid,
            critic_distinct: currentCritic,
            llm_proxy_url: currentProxy.trim() || null,
            rules: currentRules.map((r) => ({
              step: r.step.trim(),
              provider: r.provider.trim(),
              model: r.model.trim(),
              base_url: r.base_url.trim() || null,
            })),
          },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      setCriticDistinct(null);
      setProxyUrl(null);
      setRules(null);
      void qc.invalidateQueries({ queryKey: ["project-routing", pid] });
    },
  });

  if (projects.length === 0) return <Empty>No projects available to configure routing.</Empty>;

  return (
    <Card>
      <CardHeader>
        <CardTitle>Multi-Model Routing (L4) & Verified Proxy (P8)</CardTitle>
        <CardDescription>
          Route individual steps to distinct LLM providers/models, enforce Author vs Critic separation (G6), and bind the governed asac-llm-proxy.
        </CardDescription>
      </CardHeader>
      <CardContent className="grid gap-5">
        <div className="grid gap-4 sm:grid-cols-3">
          <Field id="rt-proj" label="Project">
            <select
              id="rt-proj"
              className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
              value={pid}
              onChange={(e) => {
                setSelectedPid(e.target.value);
                setCriticDistinct(null);
                setProxyUrl(null);
                setRules(null);
              }}
            >
              {projects.map((p) => (
                <option key={p.id} value={p.id}>{p.name} ({p.id})</option>
              ))}
            </select>
          </Field>
          <Field id="rt-critic" label="Author vs Critic separation (G6)">
            <select
              id="rt-critic"
              disabled={!isAdmin}
              className="h-9 w-full rounded-md border border-input bg-background px-3 text-sm"
              value={currentCritic}
              onChange={(e) => setCriticDistinct(e.target.value as "none" | "provider" | "model")}
            >
              <option value="none">None</option>
              <option value="model">Distinct model</option>
              <option value="provider">Distinct provider</option>
            </select>
          </Field>
          <Field id="rt-proxy" label="Governed LLM Proxy URL (P8)" hint="e.g. http://proxy:8095 for Verified Spend & DLP">
            <Input
              id="rt-proxy"
              disabled={!isAdmin}
              className="font-mono text-xs"
              placeholder="http://proxy:8095"
              value={currentProxy}
              onChange={(e) => setProxyUrl(e.target.value)}
            />
          </Field>
        </div>

        <div className="grid gap-2">
          <div className="text-xs font-medium text-muted-foreground uppercase tracking-wider">Step routing rules ({currentRules.length})</div>
          {currentRules.length === 0 ? (
            <p className="rounded-lg border border-dashed p-4 text-xs text-muted-foreground">No per-step routing override configured yet.</p>
          ) : (
            <div className="grid gap-2">
              {currentRules.map((r, idx) => (
                <div key={`${r.step}-${idx}`} className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/30 px-3 py-2 text-xs">
                  <Badge variant="secondary" className="font-mono">{r.step}</Badge>
                  <span className="font-mono font-medium">{r.provider}</span>
                  <span className="text-muted-foreground">→</span>
                  <span className="font-mono">{r.model}</span>
                  {r.base_url && <span className="font-mono text-muted-foreground">({r.base_url})</span>}
                  {isAdmin && (
                    <Button
                      type="button"
                      variant="ghost"
                      size="sm"
                      className="ml-auto h-7 w-7 p-0 text-destructive"
                      onClick={() => setRules(currentRules.filter((_, i) => i !== idx))}
                    >
                      <Trash2 className="size-3.5" />
                    </Button>
                  )}
                </div>
              ))}
            </div>
          )}
        </div>

        {isAdmin && (
          <div className="grid gap-3 rounded-xl border bg-muted/20 p-3 sm:grid-cols-4">
            <Input
              placeholder="Step (e.g. review)"
              className="h-8 font-mono text-xs"
              value={newRule.step}
              onChange={(e) => setNewRule({ ...newRule, step: e.target.value })}
            />
            <Input
              placeholder="Provider (anthropic, openai…)"
              className="h-8 font-mono text-xs"
              value={newRule.provider}
              onChange={(e) => setNewRule({ ...newRule, provider: e.target.value })}
            />
            <Input
              placeholder="Model id"
              className="h-8 font-mono text-xs"
              value={newRule.model}
              onChange={(e) => setNewRule({ ...newRule, model: e.target.value })}
            />
            <Button
              type="button"
              variant="outline"
              size="sm"
              className="h-8 text-xs"
              disabled={!newRule.step.trim() || !newRule.provider.trim() || !newRule.model.trim()}
              onClick={() => {
                setRules([...currentRules.filter((r) => r.step !== newRule.step.trim()), { ...newRule }]);
                setNewRule({ step: "", provider: "anthropic", model: "", base_url: "" });
              }}
            >
              <Plus className="size-3.5" /> Add rule
            </Button>
          </div>
        )}

        {save.error && <ErrorAlert title="Could not save routing">{save.error.message}</ErrorAlert>}
        {isAdmin && (
          <FormActions>
            <Button type="button" disabled={save.isPending} onClick={() => save.mutate()}>
              <Save className="size-4" /> {save.isPending ? "Saving…" : "Save routing configuration"}
            </Button>
          </FormActions>
        )}
      </CardContent>
    </Card>
  );
}

function SkillsCatalogTab() {
  const [search, setSearch] = useState("");
  const q = useQuery({
    queryKey: ["skills-catalog", search],
    queryFn: () => unwrap(api.GET("/registry/skills", { params: { query: { q: search } } })),
  });
  return (
    <TableCard
      title="OCI & Golden Path Skills Catalog (L8)"
      description="Verified skills available from configured OCI / filesystem registries and built-in ASAC templates."
    >
      <div className="border-b px-6 py-3">
        <Input
          placeholder="Search skills by name, template, or OCI ref…"
          className="max-w-md"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
      </div>
      {q.isPending ? (
        <div className="p-6"><Skeleton className="h-32" /></div>
      ) : !q.data || q.data.length === 0 ? (
        <div className="p-6"><Empty>No matching skills found in catalog.</Empty></div>
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead className="pl-6">Skill</TableHead>
              <TableHead>Reference</TableHead>
              <TableHead>Source</TableHead>
              <TableHead className="hidden md:table-cell">Description</TableHead>
              <TableHead className="pr-6 text-right">Integrity</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {q.data.map((s) => (
              <TableRow key={s.ref}>
                <TableCell className="pl-6 font-medium">{s.name}</TableCell>
                <TableCell className="font-mono text-xs">{s.ref}</TableCell>
                <TableCell><Badge variant="outline" className="font-mono text-[11px]">{s.source}</Badge></TableCell>
                <TableCell className="hidden max-w-md truncate text-xs text-muted-foreground md:table-cell">{s.description}</TableCell>
                <TableCell className="pr-6 text-right">
                  {s.verified ? <StatusBadge state="ok">Verified</StatusBadge> : <StatusBadge state="wait">Unverified</StatusBadge>}
                </TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </TableCard>
  );
}

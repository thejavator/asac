import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { FolderPlus, Plus, Sparkles } from "lucide-react";
import { useState } from "react";
import { api, csrfHeader, unwrap } from "@/api/client";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { cn } from "@/lib/utils";
import { Field } from "./app/Form";
import { ErrorAlert } from "./app/Page";

export function OnboardWizard({ go }: { go: (to: string) => void }) {
  const qc = useQueryClient();
  const [open, setOpen] = useState(false);
  const [mode, setMode] = useState<"create" | "import">("create");
  const [id, setId] = useState("");
  const [name, setName] = useState("");
  const [targetDir, setTargetDir] = useState("");
  const [template, setTemplate] = useState("bootstrap");
  const [executionMode, setExecutionMode] = useState<"auto" | "delegate" | "assist">("auto");
  const [team, setTeam] = useState("");
  const [repo, setRepo] = useState("");

  const templates = useQuery({
    enabled: open,
    queryKey: ["registry-templates"],
    queryFn: () => unwrap(api.GET("/registry/templates")),
  });

  const submit = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/projects/onboard", {
          body: {
            mode,
            id,
            name,
            target_dir: targetDir,
            template,
            execution_mode: executionMode,
            team: team || null,
            repo: repo || null,
            access: [],
          },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: (res) => {
      setOpen(false);
      setId("");
      setName("");
      setTargetDir("");
      setTeam("");
      setRepo("");
      void qc.invalidateQueries({ queryKey: ["projects"] });
      void qc.invalidateQueries({ queryKey: ["admin-projects"] });
      void qc.invalidateQueries({ queryKey: ["workspace-summary"] });
      go(`/p/${res.project.id}/settings`);
    },
  });

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button type="button" size="sm" className="shadow-sm shadow-primary/25">
          <Plus className="size-4" /> New project
        </Button>
      </DialogTrigger>
      <DialogContent className="max-w-xl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            <Sparkles className="size-4 text-primary" /> Day-0 Project Onboarding
          </DialogTitle>
          <DialogDescription>
            Create a project from a signed Golden Path template or import an existing repository into ASAC.
          </DialogDescription>
        </DialogHeader>

        <Tabs value={mode} onValueChange={(v) => setMode(v as "create" | "import")}>
          <TabsList className="grid w-full grid-cols-2">
            <TabsTrigger value="create" className="gap-1.5">
              <Sparkles className="size-3.5" /> Create from Golden Path
            </TabsTrigger>
            <TabsTrigger value="import" className="gap-1.5">
              <FolderPlus className="size-3.5" /> Import existing repo
            </TabsTrigger>
          </TabsList>
        </Tabs>

        <form
          className="grid gap-4"
          onSubmit={(e) => {
            e.preventDefault();
            submit.mutate();
          }}
        >
          <div className="grid gap-3 sm:grid-cols-2">
            <Field id="ob-id" label="Project ID" hint="Lowercase letters, digits, dashes.">
              <Input
                id="ob-id"
                required
                pattern="[a-z][a-z0-9\-]{0,40}"
                className="font-mono"
                placeholder="billing-api"
                value={id}
                onChange={(e) => setId(e.target.value)}
              />
            </Field>
            <Field id="ob-name" label="Display name">
              <Input
                id="ob-name"
                required
                placeholder="Billing API"
                value={name}
                onChange={(e) => setName(e.target.value)}
              />
            </Field>
            <Field
              id="ob-dir"
              label={mode === "create" ? "Target directory on server (optional)" : "Existing repository path on server"}
              hint={
                mode === "create"
                  ? "Leave empty to scaffold inside the shared writable state folder (e.g. /state/projects/<id> in Docker)."
                  : "Absolute path to a mounted repository."
              }
              className="sm:col-span-2"
            >
              <Input
                id="ob-dir"
                required={mode === "import"}
                className="font-mono"
                placeholder={mode === "create" ? `/state/projects/${id || "billing-api"} (auto if empty)` : "/project"}
                value={targetDir}
                onChange={(e) => setTargetDir(e.target.value)}
              />
            </Field>
            <Field id="ob-team" label="Team (optional)">
              <Input id="ob-team" placeholder="platform" value={team} onChange={(e) => setTeam(e.target.value)} />
            </Field>
            <Field
              id="ob-repo"
              label="Repository URL (optional)"
              hint="GitHub or GitLab URL auto-configures remote git delivery (deliver=true + ${vault.forge_token})."
            >
              <Input id="ob-repo" placeholder="https://github.com/org/repo" value={repo} onChange={(e) => setRepo(e.target.value)} />
            </Field>
            {mode === "create" && (
              <Field
                id="ob-exec-mode"
                label="Execution mode"
                hint="Auto picks Docker isolated (delegate) when running with a worker queue, or Local assist otherwise."
                className="sm:col-span-2"
              >
                <div className="grid grid-cols-3 gap-2">
                  {(
                    [
                      ["auto", "Auto (recommended)"],
                      ["delegate", "Docker isolated"],
                      ["assist", "Local assisted"],
                    ] as const
                  ).map(([val, lbl]) => (
                    <button
                      key={val}
                      type="button"
                      onClick={() => setExecutionMode(val)}
                      className={cn(
                        "rounded-lg border px-2.5 py-2 text-xs font-medium transition-colors",
                        executionMode === val
                          ? "border-primary bg-primary/[0.08] text-primary"
                          : "border-border bg-card text-muted-foreground hover:text-foreground",
                      )}
                    >
                      {lbl}
                    </button>
                  ))}
                </div>
              </Field>
            )}
          </div>

          <div className="grid gap-2">
            <span className="text-sm font-medium">
              {mode === "create" ? "Golden Path template" : "Fallback template (if asac.yaml is missing)"}
            </span>
            <div className="grid gap-2 sm:grid-cols-2">
              {(templates.data ?? []).map((t) => {
                const active = template === t.id;
                return (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => setTemplate(t.id)}
                    className={cn(
                      "grid gap-1 rounded-xl border p-3 text-left transition-all",
                      active
                        ? "border-primary bg-primary/[0.06] ring-2 ring-primary/20"
                        : "border-border bg-card hover:border-input",
                    )}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <span className="text-sm font-medium">{t.name}</span>
                      <Badge variant="secondary" className="font-mono text-[10px]">{t.id}</Badge>
                    </div>
                    <p className="text-xs text-muted-foreground">{t.description}</p>
                  </button>
                );
              })}
            </div>
          </div>

          {submit.error && <ErrorAlert title="Onboarding failed">{submit.error.message}</ErrorAlert>}

          <DialogFooter>
            <Button type="button" variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
            <Button type="submit" disabled={submit.isPending}>
              {submit.isPending
                ? "Onboarding…"
                : mode === "create"
                  ? "Scaffold & register project"
                  : "Import & register project"}
            </Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  );
}

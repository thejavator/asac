import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { api, setCsrf, unwrap, Unauthenticated } from "./api/client";
import { AppShell } from "./components/AppShell";
import { PageErrorBoundary } from "./components/app/ErrorBoundary";
import { ErrorAlert } from "./components/app/Page";
import { Skeleton } from "@/components/ui/skeleton";
import { AccessPage } from "./pages/Access";
import { AdminPage } from "./pages/Admin";
import { AuditPage } from "./pages/Audit";
import { CostsPage } from "./pages/Costs";
import { DecisionRoom } from "./pages/DecisionRoom";
import { ErrorsPage } from "./pages/Errors";
import { LoginPage } from "./pages/Login";
import { MemoryPage } from "./pages/Memory";
import { OverviewPage } from "./pages/Overview";
import { PipelinePage } from "./pages/Pipeline";
import { PipelineEditorPage } from "./pages/PipelineEditor";
import { ProductsPage } from "./pages/Products";
import { ProjectsPage } from "./pages/Projects";
import { ProjectSettingsPage } from "./pages/ProjectSettings";
import { RunDetailPage } from "./pages/RunDetail";
import { RunsPage } from "./pages/Runs";
import { SpecStudioPage } from "./pages/SpecStudio";
import { VariablesPage } from "./pages/Variables";
import { useRoute } from "./route";

export function App() {
  const [parts, go] = useRoute();
  const [lastProjectId, setLastProjectId] = useState<string | null>(() => {
    try {
      return window.sessionStorage.getItem("asac:active-project");
    } catch {
      return null;
    }
  });
  const me = useQuery({ queryKey: ["me"], queryFn: () => unwrap(api.GET("/me")) });
  const projects = useQuery({ queryKey: ["projects"], queryFn: () => unwrap(api.GET("/projects")), refetchInterval: 30_000 });
  useEffect(() => {
    if (me.data) setCsrf(me.data.csrf);
  }, [me.data]);

  const [first, pid, section, id, draftId] = parts;
  useEffect(() => {
    if (first === "p" && pid) {
      setLastProjectId(pid);
      try {
        window.sessionStorage.setItem("asac:active-project", pid);
      } catch {
        // ignore storage restrictions
      }
    }
  }, [first, pid]);

  const waiting = (projects.data ?? []).reduce((n, p) => n + p.my_pending_gates, 0);
  useEffect(() => {
    document.title = waiting > 0 ? `(${waiting}) ASAC` : "ASAC governance";
  }, [waiting]);

  if (me.error instanceof Unauthenticated) return <LoginPage />;
  if (me.isError) return <ErrorAlert title="Could not load your session">{me.error.message}</ErrorAlert>;
  if (!me.data) return <Skeleton className="m-6 h-40" />;

  const routeProject = first === "p" ? projects.data?.find((p) => p.id === pid) : undefined;
  const inProjectScope = Boolean(routeProject);
  const project =
    routeProject ??
    (lastProjectId ? projects.data?.find((p) => p.id === lastProjectId) : undefined);
  const mine = project?.my_pending_gates ?? 0;
  const allMine = (projects.data ?? []).reduce((n, p) => n + p.my_pending_gates, 0);
  const here = section ?? "runs";
  const isAdmin = me.data.roles.includes("admin");

  let page: React.ReactNode;
  if (first === "p" && pid && section === "decisions") page = <DecisionRoom pid={pid} me={me.data.name} go={go} />;
  else if (first === "p" && pid && section === "errors") page = <ErrorsPage pid={pid} go={go} />;
  else if (first === "p" && pid && section === "pipeline" && id === "edit") page = <PipelineEditorPage pid={pid} draftId={draftId} go={go} />;
  else if (first === "p" && pid && section === "pipeline") page = <PipelinePage pid={pid} go={go} />;
  else if (first === "p" && pid && section === "specs") page = <SpecStudioPage pid={pid} specId={id} go={go} />;
  else if (first === "p" && pid && section === "memory") page = <MemoryPage pid={pid} go={go} />;
  else if (first === "p" && pid && section === "settings") page = <ProjectSettingsPage pid={pid} go={go} />;
  else if (first === "p" && pid && section === "variables") page = <VariablesPage pid={pid} go={go} />;
  else if (first === "p" && pid && section === "access") page = <AccessPage pid={pid} go={go} />;
  else if (first === "decisions") page = <DecisionRoom me={me.data.name} go={go} />;
  else if (first === "products") page = <ProductsPage isAdmin={isAdmin} go={go} />;
  else if (first === "memory") page = <MemoryPage go={go} />;
  else if (first === "costs") page = <CostsPage go={go} />;
  else if (first === "overview") page = <OverviewPage go={go} />;
  else if (first === "admin") page = <AdminPage isAdmin={isAdmin} go={go} />;
  else if (first === "p" && pid && section === "audit") page = <AuditPage pid={pid} go={go} />;
  else if (first === "p" && pid && section === "runs" && id) page = <RunDetailPage pid={pid} runId={id} me={me.data.name} go={go} />;
  else if (first === "p" && pid) page = <RunsPage pid={pid} go={go} />;
  else page = <ProjectsPage isAdmin={isAdmin} go={go} />;

  return (
    <AppShell
      me={me.data}
      project={project}
      inProjectScope={inProjectScope}
      projects={projects.data ?? []}
      first={first}
      here={here}
      mine={mine}
      allMine={allMine}
      onClearProject={() => {
        setLastProjectId(null);
        try {
          window.sessionStorage.removeItem("asac:active-project");
        } catch {
          // ignore
        }
      }}
      go={go}
    >
      <PageErrorBoundary resetKey={parts.join("/")}>{page}</PageErrorBoundary>
    </AppShell>
  );
}

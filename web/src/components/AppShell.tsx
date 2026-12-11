import { useQuery } from "@tanstack/react-query";
import {
  ArrowLeft, BookOpen, ChartColumn, ChevronsUpDown, DollarSign, FolderOpen, GitBranch, Inbox, Layers, LogOut,
  MessageSquare, Moon, Play, Plus, ScrollText, Search, Settings, ShieldCheck, SlidersHorizontal,
  Sun, TriangleAlert,
} from "lucide-react";
import { type ComponentType, useEffect, useState } from "react";
import { api, csrfHeader, unwrap, type Schema } from "@/api/client";
import { Avatar, AvatarFallback } from "@/components/ui/avatar";
import { Button } from "@/components/ui/button";
import {
  CommandDialog, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList,
} from "@/components/ui/command";
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from "@/components/ui/dropdown-menu";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Separator } from "@/components/ui/separator";
import {
  Sidebar, SidebarContent, SidebarFooter, SidebarGroup, SidebarGroupLabel, SidebarHeader, SidebarInset, SidebarMenu,
  SidebarMenuBadge, SidebarMenuButton, SidebarMenuItem, SidebarProvider, SidebarRail, SidebarTrigger, useSidebar,
} from "@/components/ui/sidebar";
import { cn } from "@/lib/utils";
import { Link } from "./Link";

type Icon = ComponentType<{ className?: string }>;
type BadgeTone = "neutral" | "info" | "bad" | "warn";
type Item = { to: string; label: string; icon: Icon; current: boolean; badge?: number | string; tone?: BadgeTone };

const BADGE_TONE: Record<BadgeTone, string> = {
  neutral: "bg-muted text-muted-foreground border border-border",
  info: "bg-primary/10 text-primary border border-primary/25",
  bad: "bg-destructive/10 text-destructive border border-destructive/25",
  warn: "bg-warning/15 text-warning border border-warning/30",
};

function initials(name: string) {
  return name.split(/\s+/).filter(Boolean).slice(0, 2).map((w) => w[0]!.toUpperCase()).join("");
}

function NavGroup({ label, aside, items, go }: { label?: string; aside?: string; items: Item[]; go: (to: string) => void }) {
  const { setOpenMobile } = useSidebar();
  return (
    <SidebarGroup className="py-1.5">
      {label && (
        <SidebarGroupLabel className="flex items-center justify-between font-mono text-[11px] font-normal tracking-wider uppercase text-muted-foreground">
          <span>{label}</span>
          {aside && <span className="truncate normal-case tracking-normal text-muted-foreground/70">{aside}</span>}
        </SidebarGroupLabel>
      )}
      <SidebarMenu className="gap-0.5">
        {items.map((it) => (
          <SidebarMenuItem key={it.to}>
            <SidebarMenuButton
              asChild
              isActive={it.current}
              tooltip={it.label}
              className={cn(
                "h-9 rounded-lg border border-transparent text-[13.5px] text-muted-foreground hover:text-foreground",
                it.current && "border-border bg-card font-medium text-foreground shadow-2xs hover:bg-card",
              )}
            >
              <Link to={it.to} go={go} current={it.current} onNavigate={() => setOpenMobile(false)}>
                <it.icon className="size-4" />
                <span>{it.label}</span>
              </Link>
            </SidebarMenuButton>
            {it.badge !== undefined && it.badge !== 0 && (
              <SidebarMenuBadge className={cn("h-5 min-w-5 rounded-md px-1.5 font-mono text-[11px]", BADGE_TONE[it.tone ?? "neutral"])}>
                {it.badge}
              </SidebarMenuBadge>
            )}
          </SidebarMenuItem>
        ))}
      </SidebarMenu>
    </SidebarGroup>
  );
}

export function AppShell({
  me, project, inProjectScope = Boolean(project), projects, first, here, mine, allMine, onClearProject, go, children,
}: {
  me: Schema["Me"];
  project?: Schema["ProjectOut"];
  inProjectScope?: boolean;
  projects: Schema["ProjectOut"][];
  first?: string;
  here: string;
  mine: number;
  allMine: number;
  onClearProject?: () => void;
  go: (to: string) => void;
  children: React.ReactNode;
}) {
  const [cmdOpen, setCmdOpen] = useState(false);
  const [dark, setDark] = useState(() => document.documentElement.classList.contains("dark"));
  const costs = useQuery({
    queryKey: ["costs", "30d"],
    queryFn: () => unwrap(api.GET("/costs", { params: { query: { window: "30d" } } })),
    staleTime: 60_000,
  });

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") {
        e.preventDefault();
        setCmdOpen((v) => !v);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  const toggleTheme = () => {
    const next = !dark;
    document.documentElement.classList.toggle("dark", next);
    setDark(next);
  };

  const projectItems: Item[] = project
    ? [
        { to: `/p/${project.id}/specs`, label: "Specs & Chat", icon: MessageSquare, current: inProjectScope && here === "specs" },
        { to: `/p/${project.id}/runs`, label: "Runs", icon: Play, current: inProjectScope && here === "runs", badge: project.active_runs || undefined },
        { to: `/p/${project.id}/decisions`, label: "Inbox", icon: Inbox, current: inProjectScope && here === "decisions", badge: mine, tone: "info" },
        { to: `/p/${project.id}/errors`, label: "Errors", icon: TriangleAlert, current: inProjectScope && here === "errors", badge: project.problem_runs, tone: "bad" },
        { to: `/p/${project.id}/memory`, label: "Memory", icon: BookOpen, current: inProjectScope && here === "memory" },
        { to: `/p/${project.id}/pipeline`, label: "Pipeline", icon: GitBranch, current: inProjectScope && here === "pipeline" },
        {
          to: `/p/${project.id}/settings`,
          label: "Settings",
          icon: SlidersHorizontal,
          current: inProjectScope && (here === "settings" || here === "variables" || here === "access"),
        },
        { to: `/p/${project.id}/audit`, label: "Audit trail", icon: ScrollText, current: inProjectScope && here === "audit" },
      ]
    : [];

  const orgSpendBadge = costs.data && costs.data.total_cost_usd > 0 ? `$${costs.data.total_cost_usd.toFixed(0)}` : undefined;
  const orgItems: Item[] = [
    { to: "/decisions", label: "Inbox", icon: Inbox, current: !inProjectScope && first === "decisions", badge: allMine, tone: "info" },
    {
      to: "/",
      label: "Projects",
      icon: FolderOpen,
      current: !inProjectScope && first !== "decisions" && first !== "products" && first !== "costs" && first !== "memory" && first !== "admin" && first !== "overview",
      badge: projects.length || undefined,
    },
    { to: "/products", label: "Products (L5)", icon: Layers, current: !inProjectScope && first === "products" },
    { to: "/costs", label: "Costs & Budgets", icon: DollarSign, current: !inProjectScope && first === "costs", badge: orgSpendBadge },
    { to: "/memory", label: "Memory (org)", icon: BookOpen, current: !inProjectScope && first === "memory" },
    { to: "/overview", label: "Overview", icon: ChartColumn, current: !inProjectScope && first === "overview" },
    { to: "/admin", label: "Administration", icon: Settings, current: !inProjectScope && first === "admin" },
  ];

  const orgSectionTitle: Record<string, string> = {
    decisions: "Inbox",
    products: "Products (L5)",
    costs: "Costs & Budgets",
    memory: "Memory (org)",
    overview: "Overview",
    admin: "Administration",
  };

  const startRunTarget = project ? `/p/${project.id}/runs` : projects[0] ? `/p/${projects[0].id}/runs` : "/";

  return (
    <SidebarProvider>
      <Sidebar collapsible="icon" className="border-r border-sidebar-border bg-sidebar">
        <SidebarHeader className="gap-3 p-3">
          {/* Brand shield + Project Switcher (prototype signature) */}
          <div className="flex items-center gap-2.5 px-0.5">
            <button
              type="button"
              onClick={() => go("/")}
              aria-label="ASAC Home"
              className="grid size-9 shrink-0 place-items-center rounded-[11px] bg-gradient-to-br from-indigo-500 to-indigo-600 text-white shadow-sm shadow-indigo-600/30"
            >
              <ShieldCheck className="size-5" />
            </button>
            <div className="min-w-0 flex-1 group-data-[collapsible=icon]:hidden">
              <Select
                value={project?.id ?? "__all__"}
                onValueChange={(v) => {
                  if (v === "__all__") {
                    onClearProject?.();
                    go("/");
                  } else {
                    go(`/p/${v}/runs`);
                  }
                }}
              >
                <SelectTrigger className="h-6 border-0 bg-transparent px-0 py-0 text-sm font-medium shadow-none focus-visible:ring-0">
                  <SelectValue placeholder="All projects" />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="__all__">All projects</SelectItem>
                  {projects.map((p) => (
                    <SelectItem key={p.id} value={p.id}>{p.name}</SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <div className="truncate text-xs text-muted-foreground">ASAC · {me.organization}</div>
            </div>
          </div>

          {/* Search trigger (Cmd+K) */}
          <button
            type="button"
            onClick={() => setCmdOpen(true)}
            className="flex h-9 w-full items-center gap-2 rounded-lg border border-border bg-card px-2.5 text-[13px] text-muted-foreground transition-colors hover:border-input hover:text-foreground group-data-[collapsible=icon]:hidden"
          >
            <Search className="size-3.5 shrink-0" />
            <span>Search…</span>
            <kbd className="ml-auto rounded border border-border bg-muted px-1.5 py-0.5 font-mono text-[10.5px] text-muted-foreground">
              ⌘K
            </kbd>
          </button>
        </SidebarHeader>

        <SidebarContent className="px-1.5">
          {project && <NavGroup label="Project" aside={project.id} items={projectItems} go={go} />}
          <NavGroup label="Organisation" aside={me.organization} items={orgItems} go={go} />
        </SidebarContent>

        <SidebarFooter className="gap-2.5 p-3">
          {/* Compact 30-day FinOps widget (prototype signature) */}
          {costs.data && (
            <button
              type="button"
              onClick={() => go("/costs")}
              className="grid gap-1.5 rounded-xl border border-border bg-card p-3 text-left transition-colors hover:border-input group-data-[collapsible=icon]:hidden"
            >
              <div className="flex items-center justify-between text-xs text-muted-foreground">
                <span>Spend (30d)</span>
                <span className="font-mono uppercase">{costs.data.assurance}</span>
              </div>
              <div className="font-mono text-base font-semibold tracking-tight tabular-nums">
                ${costs.data.total_cost_usd.toFixed(2)}
              </div>
              <div className="font-mono text-[11px] text-muted-foreground">
                {costs.data.total_runs} runs
                {costs.data.cost_unknown_runs > 0 && ` · ${costs.data.cost_unknown_runs} unmeasured`}
              </div>
              <div className="h-1.5 w-full overflow-hidden rounded-full bg-muted">
                <div
                  className="h-full rounded-full bg-primary transition-all"
                  style={{ width: `${Math.min(100, Math.max(costs.data.total_runs > 0 ? 12 : 0, Math.round(costs.data.total_cost_usd * 2)))}%` }}
                />
              </div>
            </button>
          )}

          {/* Signed-in persona footer */}
          <SidebarMenu>
            <SidebarMenuItem>
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <SidebarMenuButton
                    size="lg"
                    className="rounded-xl border border-border bg-card shadow-2xs data-[state=open]:bg-card"
                  >
                    <Avatar className="size-8 rounded-full">
                      <AvatarFallback className="rounded-full bg-primary/15 text-xs font-medium text-primary">
                        {initials(me.name)}
                      </AvatarFallback>
                    </Avatar>
                    <div className="grid flex-1 text-left leading-tight">
                      <span className="truncate text-sm font-medium">{me.name}</span>
                      <span className="truncate text-xs text-muted-foreground">
                        {project ? `${project.roles.join(", ") || "reader"} · ${project.id}` : me.roles.join(", ")}
                      </span>
                    </div>
                    <ChevronsUpDown className="ml-auto size-4 text-muted-foreground" />
                  </SidebarMenuButton>
                </DropdownMenuTrigger>
                <DropdownMenuContent side="top" align="start" className="w-56">
                  <DropdownMenuItem
                    onSelect={() => {
                      void api.POST("/logout", { headers: csrfHeader() }).then(() => window.location.assign("/app/"));
                    }}
                  >
                    <LogOut /> Sign out
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            </SidebarMenuItem>
          </SidebarMenu>
        </SidebarFooter>
        <SidebarRail />
      </Sidebar>

      <SidebarInset className="bg-background">
        <header className="sticky top-0 z-20 flex h-14 shrink-0 items-center gap-3 border-b border-border bg-background/95 px-4 backdrop-blur md:px-7">
          <SidebarTrigger className="-ml-1" />
          <Separator orientation="vertical" className="data-[orientation=vertical]:h-4" />
          <div className="flex min-w-0 items-center gap-2 text-sm text-muted-foreground">
            {inProjectScope && project ? (
              <>
                <span className="truncate font-medium text-foreground">{project.name}</span>
                {project.forge_repo && (
                  <span className="hidden truncate font-mono text-xs text-muted-foreground md:inline">
                    · {project.forge_repo}
                  </span>
                )}
              </>
            ) : (
              <>
                <span className="truncate font-medium text-foreground">
                  {me.organization}
                  {first && orgSectionTitle[first] ? ` · ${orgSectionTitle[first]}` : ""}
                </span>
                {project && (
                  <Button
                    type="button"
                    variant="outline"
                    size="sm"
                    className="ml-1 h-7 gap-1.5 rounded-full px-2.5 text-xs font-medium text-foreground"
                    onClick={() => go(`/p/${project.id}/runs`)}
                  >
                    <ArrowLeft className="size-3" />
                    <span className="max-w-36 truncate">{project.name}</span>
                  </Button>
                )}
              </>
            )}
          </div>
          <div className="ml-auto flex items-center gap-2.5">
            <span className="hidden items-center gap-1.5 text-xs text-muted-foreground sm:inline-flex">
              <span className="size-2 rounded-full bg-success" aria-hidden="true" />
              Portal live
            </span>
            <Button
              type="button"
              variant="outline"
              size="icon"
              className="size-8"
              aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}
              onClick={toggleTheme}
            >
              {dark ? <Sun className="size-4" /> : <Moon className="size-4" />}
            </Button>
            {projects.length > 0 && (
              <Button
                type="button"
                size="sm"
                className="shadow-sm shadow-primary/25"
                onClick={() => go(startRunTarget)}
              >
                <Plus className="size-3.5" /> Start a run
              </Button>
            )}
          </div>
        </header>
        <main className="min-w-0 flex-1 bg-background p-4 md:px-7 md:py-6">{children}</main>
      </SidebarInset>

      {/* Command Palette (Cmd+K) */}
      <CommandDialog open={cmdOpen} onOpenChange={setCmdOpen} title="Quick navigation" description="Jump to any page or project.">
        <CommandInput placeholder="Jump to a project, Inbox, Costs, Settings…" />
        <CommandList>
          <CommandEmpty>No match found.</CommandEmpty>
          <CommandGroup heading="Organisation">
            <CommandItem onSelect={() => { setCmdOpen(false); go("/decisions"); }}>
              <Inbox /> Inbox {allMine > 0 ? `(${allMine} waiting)` : ""}
            </CommandItem>
            <CommandItem onSelect={() => { setCmdOpen(false); go("/"); }}>
              <FolderOpen /> Projects
            </CommandItem>
            <CommandItem onSelect={() => { setCmdOpen(false); go("/costs"); }}>
              <DollarSign /> Costs & Budgets
            </CommandItem>
            <CommandItem onSelect={() => { setCmdOpen(false); go("/overview"); }}>
              <ChartColumn /> Overview
            </CommandItem>
            <CommandItem onSelect={() => { setCmdOpen(false); go("/admin"); }}>
              <Settings /> Administration
            </CommandItem>
          </CommandGroup>
          {projects.length > 0 && (
            <CommandGroup heading="Projects">
              {projects.map((p) => (
                <CommandItem key={p.id} onSelect={() => { setCmdOpen(false); go(`/p/${p.id}/runs`); }}>
                  <Play /> {p.name}
                  <span className="ml-auto font-mono text-xs text-muted-foreground">{p.id}</span>
                </CommandItem>
              ))}
            </CommandGroup>
          )}
          {project && (
            <CommandGroup heading={`Current project (${project.name})`}>
              <CommandItem onSelect={() => { setCmdOpen(false); go(`/p/${project.id}/settings`); }}>
                <SlidersHorizontal /> Project Settings
              </CommandItem>
              <CommandItem onSelect={() => { setCmdOpen(false); go(`/p/${project.id}/pipeline`); }}>
                <GitBranch /> Pipeline
              </CommandItem>
              <CommandItem onSelect={() => { setCmdOpen(false); go(`/p/${project.id}/audit`); }}>
                <ScrollText /> Audit trail
              </CommandItem>
            </CommandGroup>
          )}
        </CommandList>
      </CommandDialog>
    </SidebarProvider>
  );
}

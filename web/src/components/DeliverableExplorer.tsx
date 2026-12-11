import {
  ChevronDown, ChevronRight, FileCode2, FileJson, FileText, Folder, FolderOpen, Search, Terminal,
} from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { DeliverablePreview, type PreviewTarget } from "./DeliverablePreview";
import { Badge } from "@/components/ui/badge";
import { Input } from "@/components/ui/input";
import { cn } from "@/lib/utils";

export interface ExplorerFileItem {
  id: string;
  label: string;
  folder: string;
  basename: string;
  stepId: string;
  kind: "file" | "artifact";
  change?: string;
  size?: number;
  sha?: string;
  target: PreviewTarget;
  downloadHref?: string;
}

function fileIcon(name: string, kind: "file" | "artifact") {
  const low = name.toLowerCase();
  if (kind === "artifact" && low.endsWith("-output.txt")) return Terminal;
  if (low.endsWith(".json") || low.endsWith(".yaml") || low.endsWith(".yml") || low.endsWith(".toml")) return FileJson;
  if (low.endsWith(".md") || low.endsWith(".txt")) return FileText;
  return FileCode2;
}

function splitPath(path: string, kind: "file" | "artifact"): { folder: string; basename: string } {
  if (kind === "artifact") {
    return { folder: "Stored artifacts", basename: path };
  }
  const idx = path.lastIndexOf("/");
  if (idx < 0) return { folder: "/", basename: path };
  return { folder: path.slice(0, idx), basename: path.slice(idx + 1) };
}

export function buildExplorerItems(
  files: Array<{ path: string; step_id: string; change: string; commit_sha: string }>,
  artifacts: Array<{ name: string; step_id: string; size: number }>,
  artifactHref: (name: string) => string,
): ExplorerFileItem[] {
  const list: ExplorerFileItem[] = [];
  for (const f of files) {
    if (f.change === "deleted") continue;
    const { folder, basename } = splitPath(f.path, "file");
    list.push({
      id: `file:${f.commit_sha}:${f.path}`,
      label: f.path,
      folder,
      basename,
      stepId: f.step_id,
      kind: "file",
      change: f.change,
      sha: f.commit_sha,
      target: { kind: "file", sha: f.commit_sha, path: f.path },
    });
  }
  for (const a of artifacts) {
    const { folder, basename } = splitPath(a.name, "artifact");
    list.push({
      id: `artifact:${a.name}`,
      label: a.name,
      folder,
      basename,
      stepId: a.step_id,
      kind: "artifact",
      size: a.size,
      target: { kind: "artifact", name: a.name },
      downloadHref: artifactHref(a.name),
    });
  }
  return list;
}

export function DeliverableExplorer({
  pid,
  runId,
  items,
  selectedTarget,
  onSelectTarget,
  showStepFilter = true,
  emptyMessage = "No files produced yet.",
}: {
  pid: string;
  runId: string;
  items: ExplorerFileItem[];
  selectedTarget?: PreviewTarget | null;
  onSelectTarget?: (t: PreviewTarget) => void;
  showStepFilter?: boolean;
  emptyMessage?: string;
}) {
  const [query, setQuery] = useState("");
  const [stepFilter, setStepFilter] = useState<string>("all");
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});
  const [internalId, setInternalId] = useState<string | null>(null);

  const steps = useMemo(() => {
    const set = new Set<string>();
    for (const it of items) if (it.stepId) set.add(it.stepId);
    return Array.from(set);
  }, [items]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return items.filter((it) => {
      if (stepFilter !== "all" && it.stepId !== stepFilter) return false;
      if (q && !it.label.toLowerCase().includes(q) && !it.stepId.toLowerCase().includes(q)) return false;
      return true;
    });
  }, [items, query, stepFilter]);

  const groups = useMemo(() => {
    const map = new Map<string, ExplorerFileItem[]>();
    for (const it of filtered) {
      const arr = map.get(it.folder) ?? [];
      arr.push(it);
      map.set(it.folder, arr);
    }
    return Array.from(map.entries()).sort(([a], [b]) => {
      if (a === "Stored artifacts") return 1;
      if (b === "Stored artifacts") return -1;
      if (a === "/") return -1;
      if (b === "/") return 1;
      return a.localeCompare(b);
    });
  }, [filtered]);

  const flatOrder = useMemo(() => groups.flatMap(([, arr]) => arr), [groups]);

  // Resolve active item: explicit selectedTarget -> internalId -> first visible item.
  const activeItem = useMemo(() => {
    if (selectedTarget) {
      const match = flatOrder.find((it) =>
        selectedTarget.kind === "artifact"
          ? it.target.kind === "artifact" && it.target.name === selectedTarget.name
          : it.target.kind === "file" && it.target.path === selectedTarget.path && it.target.sha === selectedTarget.sha,
      );
      if (match) return match;
    }
    if (internalId) {
      const match = flatOrder.find((it) => it.id === internalId);
      if (match) return match;
    }
    return flatOrder[0] ?? null;
  }, [flatOrder, selectedTarget, internalId]);

  useEffect(() => {
    if (activeItem && !internalId) setInternalId(activeItem.id);
  }, [activeItem, internalId]);

  const pick = (it: ExplorerFileItem) => {
    setInternalId(it.id);
    onSelectTarget?.(it.target);
  };

  const handleTreeKeyDown = (e: React.KeyboardEvent) => {
    if (flatOrder.length === 0) return;
    const idx = activeItem ? flatOrder.findIndex((x) => x.id === activeItem.id) : -1;
    if (e.key === "ArrowDown") {
      e.preventDefault();
      pick(flatOrder[Math.min(flatOrder.length - 1, idx + 1)]!);
    } else if (e.key === "ArrowUp") {
      e.preventDefault();
      pick(flatOrder[Math.max(0, idx - 1)]!);
    }
  };

  if (items.length === 0) {
    return <p className="rounded-lg border border-dashed p-6 text-center text-sm text-muted-foreground">{emptyMessage}</p>;
  }

  return (
    <div className="grid grid-cols-[minmax(0,1fr)] gap-4 rounded-xl border bg-card p-3 lg:grid-cols-[18rem_minmax(0,1fr)]">
      {/* Left pane: searchable grouped file tree */}
      <div className="flex min-w-0 flex-col gap-2.5 lg:border-r lg:pr-3">
        <div className="relative">
          <Search className="pointer-events-none absolute top-1/2 left-2.5 size-3.5 -translate-y-1/2 text-muted-foreground" />
          <Input
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder={`Filter ${items.length} files…`}
            className="h-8 pl-8 text-xs"
            aria-label="Filter files"
          />
        </div>

        {showStepFilter && steps.length > 1 && (
          <div className="flex flex-wrap gap-1">
            <button
              type="button"
              onClick={() => setStepFilter("all")}
              className={cn(
                "rounded-md border px-2 py-0.5 text-[11px] font-medium transition-colors",
                stepFilter === "all"
                  ? "border-primary bg-primary/10 text-primary"
                  : "border-border text-muted-foreground hover:text-foreground",
              )}
            >
              All ({items.length})
            </button>
            {steps.map((s) => (
              <button
                key={s}
                type="button"
                onClick={() => setStepFilter(s)}
                className={cn(
                  "rounded-md border px-2 py-0.5 text-[11px] font-medium transition-colors",
                  stepFilter === s
                    ? "border-primary bg-primary/10 text-primary"
                    : "border-border text-muted-foreground hover:text-foreground",
                )}
              >
                {s}
              </button>
            ))}
          </div>
        )}

        <div
          role="listbox"
          aria-label="Generated files"
          tabIndex={0}
          onKeyDown={handleTreeKeyDown}
          className="grid max-h-[36rem] gap-1 overflow-auto pr-0.5 focus-visible:outline-none"
        >
          {groups.length === 0 ? (
            <p className="p-3 text-center text-xs text-muted-foreground">No matching files.</p>
          ) : (
            groups.map(([folder, arr]) => {
              const isCollapsed = Boolean(collapsed[folder]);
              return (
                <div key={folder} className="grid gap-0.5">
                  <button
                    type="button"
                    onClick={() => setCollapsed((c) => ({ ...c, [folder]: !c[folder] }))}
                    className="flex items-center gap-1.5 rounded-md px-1.5 py-1 text-left text-[11px] font-medium text-muted-foreground hover:bg-accent/50 hover:text-foreground"
                  >
                    {isCollapsed ? <ChevronRight className="size-3 shrink-0" /> : <ChevronDown className="size-3 shrink-0" />}
                    {isCollapsed ? <Folder className="size-3.5 shrink-0" /> : <FolderOpen className="size-3.5 shrink-0" />}
                    <span className="truncate font-mono">{folder}</span>
                    <span className="ml-auto font-mono text-[10px] opacity-70">{arr.length}</span>
                  </button>
                  {!isCollapsed &&
                    arr.map((it) => {
                      const Icon = fileIcon(it.basename, it.kind);
                      const isActive = activeItem?.id === it.id;
                      return (
                        <button
                          key={it.id}
                          type="button"
                          role="option"
                          aria-selected={isActive}
                          onClick={() => pick(it)}
                          className={cn(
                            "flex w-full items-center gap-2 rounded-md py-1.5 pr-2 pl-5 text-left text-xs transition-colors",
                            isActive
                              ? "bg-primary/10 font-medium text-primary"
                              : "text-foreground/85 hover:bg-accent/60",
                          )}
                        >
                          <Icon className="size-3.5 shrink-0 opacity-75" />
                          <span className="min-w-0 flex-1 truncate font-mono">{it.basename}</span>
                          {it.change && (
                            <Badge
                              variant={it.change === "deleted" ? "destructive" : "secondary"}
                              className={cn(
                                "h-4 px-1 font-mono text-[10px]",
                                it.change === "added" && "bg-success/15 text-success",
                                it.change === "modified" && "bg-warning/15 text-warning",
                              )}
                            >
                              {it.change === "added" ? "+" : it.change === "deleted" ? "−" : "~"}
                            </Badge>
                          )}
                        </button>
                      );
                    })}
                </div>
              );
            })
          )}
        </div>
      </div>

      {/* Right pane: instant rich preview */}
      <div className="min-w-0">
        {activeItem ? (
          <DeliverablePreview
            pid={pid}
            runId={runId}
            target={activeItem.target}
            downloadHref={activeItem.downloadHref}
            embedded
          />
        ) : (
          <p className="p-6 text-center text-sm text-muted-foreground">Select a file on the left to inspect it.</p>
        )}
      </div>
    </div>
  );
}

import { useQuery } from "@tanstack/react-query";
import { Check, Code2, Copy, Download, Eye, FileText, ShieldAlert, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";
import { api, unwrap } from "../api/client";
import { parseAgentOutput } from "../lib/agentOutput";
import { Markdown } from "./Markdown";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";

export type PreviewTarget =
  | { kind: "artifact"; name: string }
  | { kind: "file"; sha: string; path: string };

function isMarkdownName(name: string): boolean {
  const low = name.toLowerCase();
  return low.endsWith(".md") || low.endsWith(".mdx") || low.endsWith(".markdown");
}

function isJsonName(name: string): boolean {
  return name.toLowerCase().endsWith(".json");
}

export function DeliverablePreview({
  pid,
  runId,
  target,
  onClose,
  embedded = false,
  downloadHref,
}: {
  pid: string;
  runId: string;
  target: PreviewTarget;
  onClose?: () => void;
  embedded?: boolean;
  downloadHref?: string;
}) {
  const key =
    target.kind === "artifact"
      ? ["artifact-content", pid, runId, target.name]
      : ["file-content", pid, runId, target.sha, target.path];

  const q = useQuery({
    queryKey: key,
    queryFn: () =>
      target.kind === "artifact"
        ? unwrap(
            api.GET("/projects/{pid}/runs/{run_id}/artifacts/{name}/content", {
              params: { path: { pid, run_id: runId, name: target.name } },
            }),
          )
        : unwrap(
            api.GET("/projects/{pid}/runs/{run_id}/files/content", {
              params: {
                path: { pid, run_id: runId },
                query: { sha: target.sha, path: target.path },
              },
            }),
          ),
  });

  const label = target.kind === "artifact" ? target.name : target.path;
  const [viewMode, setViewMode] = useState<"formatted" | "raw">("formatted");
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    setViewMode("formatted");
    setCopied(false);
  }, [label]);

  const parsed = useMemo(() => {
    const content = q.data?.content ?? "";
    if (!content) return null;
    const agent = parseAgentOutput(content);
    if (agent.isReport) return { kind: "agent" as const, agent };
    if (isMarkdownName(label)) return { kind: "markdown" as const, text: content };
    if (isJsonName(label)) {
      try {
        return { kind: "json" as const, pretty: JSON.stringify(JSON.parse(content), null, 2), raw: content };
      } catch {
        return { kind: "code" as const, text: content };
      }
    }
    return { kind: "code" as const, text: content };
  }, [q.data?.content, label]);

  const canToggleFormatted = parsed?.kind === "agent" || parsed?.kind === "markdown" || parsed?.kind === "json";

  const copyContent = () => {
    if (!q.data?.content) return;
    const text =
      parsed?.kind === "agent" && viewMode === "formatted"
        ? parsed.agent.markdown
        : parsed?.kind === "agent"
          ? parsed.agent.prettyRaw
          : parsed?.kind === "json" && viewMode === "formatted"
            ? parsed.pretty
            : q.data.content;
    void navigator.clipboard?.writeText(text).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1800);
    });
  };

  const body = (
    <>
      {q.isPending && <Skeleton className="h-56 w-full" />}
      {q.isError && (
        <Alert variant="destructive" role="alert">
          <AlertTitle>Could not load deliverable content</AlertTitle>
          <AlertDescription>{q.error.message}</AlertDescription>
        </Alert>
      )}
      {q.data && q.data.binary && (
        <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">
          Binary file ({q.data.size.toLocaleString("en")} B) — preview is not available.
        </p>
      )}
      {q.data && !q.data.binary && !q.data.content && (
        <p className="rounded-lg border border-dashed p-4 text-sm text-muted-foreground">(empty file)</p>
      )}
      {q.data && !q.data.binary && q.data.content && parsed && (
        <div className="grid gap-3">
          {parsed.kind === "agent" && viewMode === "formatted" ? (
            <>
              {(parsed.agent.costUsd !== undefined ||
                parsed.agent.durationMs !== undefined ||
                parsed.agent.numTurns !== undefined ||
                parsed.agent.tokens !== undefined) && (
                <div className="flex flex-wrap items-center gap-2 rounded-lg border bg-muted/35 px-3 py-2 text-xs text-muted-foreground">
                  <Badge variant={parsed.agent.isError ? "destructive" : "secondary"} className="font-mono text-[11px]">
                    Agent report
                  </Badge>
                  {parsed.agent.costUsd !== undefined && (
                    <span className="font-mono">${parsed.agent.costUsd.toFixed(4)}</span>
                  )}
                  {parsed.agent.durationMs !== undefined && (
                    <span className="font-mono">{(parsed.agent.durationMs / 1000).toFixed(1)}s</span>
                  )}
                  {parsed.agent.numTurns !== undefined && (
                    <span className="font-mono">{parsed.agent.numTurns} turns</span>
                  )}
                  {parsed.agent.tokens !== undefined && (
                    <span className="font-mono">{parsed.agent.tokens.toLocaleString("en")} tokens</span>
                  )}
                  {parsed.agent.denials.length > 0 && (
                    <Badge variant="outline" className="ml-auto gap-1 border-warning/40 text-warning">
                      <ShieldAlert className="size-3" />
                      {parsed.agent.denials.length} tool denial{parsed.agent.denials.length > 1 ? "s" : ""}
                    </Badge>
                  )}
                </div>
              )}
              <div className="max-h-[36rem] overflow-auto rounded-lg border bg-card p-4">
                <Markdown>{parsed.agent.markdown}</Markdown>
              </div>
              {parsed.agent.denials.length > 0 && (
                <details className="rounded-lg border bg-muted/25 px-3 py-2 text-xs">
                  <summary className="cursor-pointer font-medium text-muted-foreground">
                    Permission denials recorded during execution ({parsed.agent.denials.length})
                  </summary>
                  <ul className="mt-2 grid gap-1.5 font-mono text-[11px] text-muted-foreground">
                    {parsed.agent.denials.map((d, i) => (
                      <li key={i} className="rounded border bg-background px-2 py-1 break-all">
                        <span className="font-semibold text-foreground">{d.tool}</span>
                        {d.detail ? `: ${d.detail.slice(0, 240)}${d.detail.length > 240 ? "…" : ""}` : ""}
                      </li>
                    ))}
                  </ul>
                </details>
              )}
            </>
          ) : parsed.kind === "markdown" && viewMode === "formatted" ? (
            <div className="max-h-[36rem] overflow-auto rounded-lg border bg-card p-4">
              <Markdown>{parsed.text}</Markdown>
            </div>
          ) : (
            <CodeBlock
              text={
                parsed.kind === "agent"
                  ? parsed.agent.prettyRaw
                  : parsed.kind === "json" && viewMode === "formatted"
                    ? parsed.pretty
                    : q.data.content
              }
            />
          )}
        </div>
      )}
    </>
  );

  const headerActions = (
    <div className="flex shrink-0 flex-wrap items-center gap-1.5">
      {canToggleFormatted && (
        <div className="inline-flex rounded-md border bg-muted/40 p-0.5 text-xs">
          <button
            type="button"
            onClick={() => setViewMode("formatted")}
            className={`inline-flex items-center gap-1 rounded px-2 py-0.5 font-medium transition-colors ${
              viewMode === "formatted" ? "bg-background text-foreground shadow-2xs" : "text-muted-foreground hover:text-foreground"
            }`}
          >
            <Eye className="size-3" /> Formatted
          </button>
          <button
            type="button"
            onClick={() => setViewMode("raw")}
            className={`inline-flex items-center gap-1 rounded px-2 py-0.5 font-medium transition-colors ${
              viewMode === "raw" ? "bg-background text-foreground shadow-2xs" : "text-muted-foreground hover:text-foreground"
            }`}
          >
            <Code2 className="size-3" /> Raw
          </button>
        </div>
      )}
      {q.data && !q.data.binary && q.data.content && (
        <Button type="button" variant="outline" size="sm" className="h-7 px-2 text-xs" onClick={copyContent}>
          {copied ? <Check className="size-3.5 text-success" /> : <Copy className="size-3.5" />}
          {copied ? "Copied" : "Copy"}
        </Button>
      )}
      {downloadHref && (
        <Button asChild variant="outline" size="sm" className="h-7 px-2 text-xs">
          <a href={downloadHref} download>
            <Download className="size-3.5" /> Download
          </a>
        </Button>
      )}
      {!embedded && onClose && (
        <Button type="button" variant="ghost" size="sm" className="h-7 w-7 p-0" onClick={onClose} aria-label="Close preview">
          <X className="size-4" />
        </Button>
      )}
    </div>
  );

  if (embedded) {
    return (
      <div className="flex min-w-0 flex-col gap-3">
        <div className="flex flex-wrap items-start justify-between gap-2 border-b pb-3">
          <div className="min-w-0 grid gap-1">
            <div className="flex items-center gap-2 font-mono text-sm font-medium break-all">
              <FileText className="size-4 shrink-0 text-muted-foreground" />
              <span>{label}</span>
            </div>
            <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
              <span>{target.kind === "artifact" ? "Stored artifact" : `Commit ${target.sha.slice(0, 12)}`}</span>
              {q.data && <span className="font-mono">{q.data.size.toLocaleString("en")} B</span>}
              {q.data?.truncated && <Badge variant="outline">Truncated at 256 KiB</Badge>}
              {q.data?.binary && <Badge variant="secondary">Binary file</Badge>}
            </div>
          </div>
          {headerActions}
        </div>
        {body}
      </div>
    );
  }

  return (
    <Card className="border-primary/30">
      <CardHeader className="flex flex-row items-start justify-between gap-3 pb-3">
        <div className="min-w-0 grid gap-1">
          <CardTitle className="flex items-center gap-2 font-mono text-sm break-all">
            <FileText className="size-4 shrink-0 text-muted-foreground" />
            {label}
          </CardTitle>
          <CardDescription className="flex flex-wrap items-center gap-2 text-xs">
            <span>{target.kind === "artifact" ? "Stored artifact" : `Commit ${target.sha.slice(0, 12)}`}</span>
            {q.data && <span className="font-mono">{q.data.size.toLocaleString("en")} B</span>}
            {q.data?.truncated && <Badge variant="outline">Truncated at 256 KiB</Badge>}
            {q.data?.binary && <Badge variant="secondary">Binary file</Badge>}
          </CardDescription>
        </div>
        {headerActions}
      </CardHeader>
      <CardContent>{body}</CardContent>
    </Card>
  );
}

function CodeBlock({ text }: { text: string }) {
  const lines = text.split("\n");
  return (
    <div
      tabIndex={0}
      className="max-h-[36rem] overflow-auto rounded-lg border bg-muted/40 font-mono text-xs leading-relaxed focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
    >
      <table className="w-full border-collapse">
        <tbody>
          {lines.map((line, i) => (
            <tr key={i} className="hover:bg-accent/30">
              <td className="w-10 select-none border-r border-border/60 bg-muted/50 px-2.5 py-0.5 text-right text-[11px] text-muted-foreground/70 tabular-nums align-top">
                {i + 1}
              </td>
              <td className="px-3 py-0.5 whitespace-pre-wrap break-all align-top">{line || " "}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

import { useQuery } from "@tanstack/react-query";
import { FileText, X } from "lucide-react";
import { api, unwrap } from "../api/client";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";

export type PreviewTarget =
  | { kind: "artifact"; name: string }
  | { kind: "file"; sha: string; path: string };

export function DeliverablePreview({
  pid,
  runId,
  target,
  onClose,
}: {
  pid: string;
  runId: string;
  target: PreviewTarget;
  onClose: () => void;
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
        <Button type="button" variant="ghost" size="sm" onClick={onClose} aria-label="Close preview">
          <X className="size-4" />
        </Button>
      </CardHeader>
      <CardContent>
        {q.isPending && <Skeleton className="h-40 w-full" />}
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
        {q.data && !q.data.binary && (
          <pre
            tabIndex={0}
            className="max-h-[32rem] overflow-auto rounded-lg border bg-muted/50 p-4 font-mono text-xs leading-relaxed whitespace-pre-wrap break-words focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none"
          >
            {q.data.content || "(empty file)"}
          </pre>
        )}
      </CardContent>
    </Card>
  );
}

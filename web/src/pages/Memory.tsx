import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { BookOpen, Check, Plus, X } from "lucide-react";
import { useState } from "react";
import { api, csrfHeader, unwrap } from "../api/client";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "@/components/ui/card";
import {
  Dialog, DialogContent, DialogDescription, DialogFooter, DialogHeader, DialogTitle, DialogTrigger,
} from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { Textarea } from "@/components/ui/textarea";
import { Field } from "../components/app/Form";
import { Crumbs, Empty, ErrorAlert, Page, PageHeader } from "../components/app/Page";
import { Link } from "../components/Link";
import { Markdown } from "../components/Markdown";
import { StatusBadge } from "../components/StatusBadge";

export function MemoryPage({ pid, go }: { pid?: string; go: (to: string) => void }) {
  const qc = useQueryClient();
  const q = useQuery({
    queryKey: ["memory", pid ?? "org"],
    queryFn: () =>
      pid
        ? unwrap(api.GET("/projects/{pid}/memory", { params: { path: { pid } } }))
        : unwrap(api.GET("/memory")),
  });

  const [open, setOpen] = useState(false);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [category, setCategory] = useState("convention");

  const propose = useMutation({
    mutationFn: () =>
      unwrap(
        api.POST("/projects/{pid}/memory", {
          params: { path: { pid: pid! } },
          body: { title, body, category, scope: "project" },
          headers: csrfHeader(),
        }),
      ),
    onSuccess: () => {
      setOpen(false);
      setTitle("");
      setBody("");
      void qc.invalidateQueries({ queryKey: ["memory"] });
    },
  });

  const decide = useMutation({
    mutationFn: ({ id, action }: { id: string; action: "approve" | "dismiss" }) =>
      unwrap(
        action === "approve"
          ? api.POST("/memory/{memory_id}/approve", { params: { path: { memory_id: id } }, headers: csrfHeader() })
          : api.POST("/memory/{memory_id}/dismiss", { params: { path: { memory_id: id } }, headers: csrfHeader() }),
      ),
    onSuccess: () => void qc.invalidateQueries({ queryKey: ["memory"] }),
  });

  const items = q.data ?? [];
  const pending = items.filter((m) => m.status === "pending");
  const approved = items.filter((m) => m.status === "approved");
  const dismissed = items.filter((m) => m.status === "dismissed");

  const renderList = (list: typeof items, emptyMsg: string) => {
    if (list.length === 0) return <Empty>{emptyMsg}</Empty>;
    return (
      <div className="grid gap-4">
        {list.map((m) => (
          <Card key={m.memory_id} className="rounded-2xl">
            <CardHeader className="pb-3">
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge state={m.status === "approved" ? "ok" : m.status === "pending" ? "wait" : "idle"}>
                  {m.status}
                </StatusBadge>
                <Badge variant="outline" className="font-mono text-xs">{m.scope}</Badge>
                <Badge variant="secondary" className="font-mono text-xs">{m.category}</Badge>
                {!pid && <Badge variant="outline" className="font-mono text-xs">{m.project_id}</Badge>}
              </div>
              <CardTitle className="text-base">{m.title}</CardTitle>
              <CardDescription className="font-mono text-xs">
                {m.memory_id} · created {m.created_at}
                {m.source_run_id && (
                  <>
                    {" · from "}
                    <Link to={`/p/${m.project_id}/runs/${m.source_run_id}`} go={go} className="underline underline-offset-4">
                      {m.source_run_id}
                    </Link>
                    {m.source_step && ` (${m.source_step})`}
                  </>
                )}
                {m.decided_by && <> · {m.status} by {m.decided_by}</>}
              </CardDescription>
            </CardHeader>
            <CardContent className="text-sm">
              <Markdown>{m.body}</Markdown>
            </CardContent>
            {m.status === "pending" && (
              <CardFooter className="flex flex-wrap gap-2 border-t pt-4">
                <Button
                  type="button"
                  size="sm"
                  disabled={decide.isPending}
                  onClick={() => decide.mutate({ id: m.memory_id, action: "approve" })}
                >
                  <Check className="size-3.5" /> Approve & promote
                </Button>
                <Button
                  type="button"
                  size="sm"
                  variant="outline"
                  disabled={decide.isPending}
                  onClick={() => decide.mutate({ id: m.memory_id, action: "dismiss" })}
                >
                  <X className="size-3.5" /> Dismiss
                </Button>
              </CardFooter>
            )}
          </Card>
        ))}
      </div>
    );
  };

  return (
    <Page wide>
      <Crumbs
        go={go}
        items={[
          { label: "Projects", to: "/" },
          ...(pid ? [{ label: pid, to: `/p/${pid}/runs` }] : []),
          { label: "Memory (L9)" },
        ]}
      />
      <PageHeader
        title={pid ? `Memory · ${pid}` : "Organisation Memory (L9)"}
        description="Notes proposed by agents or engineers. Only human-approved notes are promoted into agent context."
        badge={<Badge variant="secondary" className="gap-1"><BookOpen className="size-3" /> {approved.length} approved</Badge>}
        actions={
          pid ? (
            <Dialog open={open} onOpenChange={setOpen}>
              <DialogTrigger asChild>
                <Button size="sm"><Plus className="size-4" /> Propose note</Button>
              </DialogTrigger>
              <DialogContent>
                <DialogHeader>
                  <DialogTitle>Propose a memory note</DialogTitle>
                  <DialogDescription>Enters the governance queue for Tech Lead / Admin approval.</DialogDescription>
                </DialogHeader>
                <form
                  className="grid gap-4"
                  onSubmit={(e) => {
                    e.preventDefault();
                    propose.mutate();
                  }}
                >
                  <Field id="mem-title" label="Title">
                    <Input id="mem-title" required value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Always round VAT per subtotal" />
                  </Field>
                  <Field id="mem-cat" label="Category">
                    <Select value={category} onValueChange={setCategory}>
                      <SelectTrigger id="mem-cat"><SelectValue /></SelectTrigger>
                      <SelectContent>
                        <SelectItem value="convention">Convention</SelectItem>
                        <SelectItem value="architecture">Architecture</SelectItem>
                        <SelectItem value="security">Security</SelectItem>
                        <SelectItem value="gotcha">Gotcha / Pitfall</SelectItem>
                      </SelectContent>
                    </Select>
                  </Field>
                  <Field id="mem-body" label="Note content (Markdown)">
                    <Textarea id="mem-body" required rows={4} value={body} onChange={(e) => setBody(e.target.value)} />
                  </Field>
                  {propose.error && <ErrorAlert title="Could not save proposal">{propose.error.message}</ErrorAlert>}
                  <DialogFooter>
                    <Button type="button" variant="outline" onClick={() => setOpen(false)}>Cancel</Button>
                    <Button type="submit" disabled={propose.isPending}>Submit proposal</Button>
                  </DialogFooter>
                </form>
              </DialogContent>
            </Dialog>
          ) : undefined
        }
      />

      {q.isError && <ErrorAlert title="Could not load memory">{q.error.message}</ErrorAlert>}
      {decide.error && <ErrorAlert title="Could not update memory note">{decide.error.message}</ErrorAlert>}
      {q.isPending && <Skeleton className="h-48" />}

      {q.data && (
        <Tabs defaultValue="pending" className="gap-4">
          <TabsList>
            <TabsTrigger value="pending">
              Proposals <Badge variant="secondary" className="ml-1.5">{pending.length}</Badge>
            </TabsTrigger>
            <TabsTrigger value="approved">
              Approved <Badge variant="secondary" className="ml-1.5">{approved.length}</Badge>
            </TabsTrigger>
            <TabsTrigger value="dismissed">
              Dismissed <Badge variant="secondary" className="ml-1.5">{dismissed.length}</Badge>
            </TabsTrigger>
          </TabsList>
          <TabsContent value="pending">{renderList(pending, "No pending memory proposals.")}</TabsContent>
          <TabsContent value="approved">{renderList(approved, "No approved memory notes yet.")}</TabsContent>
          <TabsContent value="dismissed">{renderList(dismissed, "No dismissed notes.")}</TabsContent>
        </Tabs>
      )}
    </Page>
  );
}

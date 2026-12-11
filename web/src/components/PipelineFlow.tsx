import { Check, Circle, Loader, Square, X } from "lucide-react";
import { type ComponentType, useEffect, useRef } from "react";
import { cn } from "@/lib/utils";
import { stepLabel, stepState, type State } from "@/lib/status";

const ICON: Record<State, ComponentType<{ className?: string }>> = { ok: Check, wait: Loader, bad: X, stop: Square, idle: Circle };

const NODE: Record<State, string> = {
  ok: "border-input bg-card",
  wait: "border-[1.5px] border-primary bg-primary/[0.06]",
  bad: "border-destructive/60 bg-destructive/[0.05]",
  stop: "border-border bg-muted",
  idle: "border-dashed border-input bg-transparent text-muted-foreground",
};
const DOT: Record<State, string> = {
  ok: "bg-success/15 text-success",
  wait: "border border-primary/30 bg-card text-primary",
  bad: "bg-destructive/15 text-destructive",
  stop: "bg-secondary text-secondary-foreground",
  idle: "bg-muted text-muted-foreground",
};

/** Steps of a run as a left-to-right chain matching portal-shadcn-full.html. */
export function PipelineFlow({
  steps, current, onPick, changeRequestId,
}: {
  steps: { id: string; status: string }[];
  current?: string;
  onPick: (id: string) => void;
  changeRequestId?: string | null;
}) {
  const list = useRef<HTMLOListElement>(null);
  useEffect(() => {
    const box = list.current;
    const el = box?.querySelector<HTMLElement>('[aria-current="step"]');
    if (!box || !el) return;
    const target = el.offsetLeft - (box.clientWidth - el.offsetWidth) / 2;
    box.scrollTo?.({ left: Math.max(0, target), behavior: "smooth" });
  }, [current]);
  const names = steps.map((s) => `${stepLabel(s.id, changeRequestId)} ${stepState(s.status)[1]}`).join(", ");
  return (
    <ol ref={list} className="flex w-full min-w-0 items-end overflow-x-auto p-1.5" aria-label={`Pipeline: ${names}`}>
      {steps.map((s, i) => {
        const [state, label] = stepState(s.status);
        const Icon = ICON[state];
        const next = steps[i + 1] && stepState(steps[i + 1]!.status)[0];
        return (
          <li key={s.id} className="flex min-w-[11rem] flex-1 shrink-0 items-end">
            <div className="grid min-w-0 flex-1 gap-1.5">
              <span className="pl-0.5 font-mono text-[10.5px] tracking-wider uppercase text-muted-foreground/75">
                Step {i + 1}
              </span>
              <button
                type="button"
                onClick={() => onPick(s.id)}
                aria-current={s.id === current ? "step" : undefined}
                className={cn(
                  "flex min-w-[9rem] items-center gap-2.5 rounded-xl border px-3 py-2.5 text-left transition-all hover:shadow-sm",
                  "focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none",
                  NODE[state],
                  s.id === current && "border-primary ring-4 ring-primary/15",
                )}
              >
                <span className={cn("grid size-7 shrink-0 place-items-center rounded-full", DOT[state])}>
                  <Icon className="size-3.5" />
                </span>
                <span className="min-w-0">
                  <span className="block truncate text-[13.5px] font-medium">{stepLabel(s.id, changeRequestId)}</span>
                  <span className="block truncate font-mono text-[11.5px] text-muted-foreground">{label}</span>
                </span>
              </button>
            </div>
            {i < steps.length - 1 && (
              <span
                aria-hidden="true"
                className={cn(
                  "mx-1.5 mb-[22px] w-5 shrink-0",
                  state === "ok" && next !== "idle"
                    ? "h-0.5 rounded-full bg-primary"
                    : "border-t-2 border-dashed border-input",
                )}
              />
            )}
          </li>
        );
      })}
    </ol>
  );
}

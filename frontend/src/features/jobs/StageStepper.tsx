import { AlertTriangle, Check, Circle, Loader2, MinusCircle, RotateCw, X } from "lucide-react";
import { computeStages, type StageStatus } from "./stages";
import type { JobDetail } from "@/api/types";
import { formatDuration, humanize } from "@/lib/format";
import { cn } from "@/lib/utils";

const ICON: Record<StageStatus, React.ReactNode> = {
  done: <Check className="h-3 w-3" />,
  current: <Loader2 className="h-3 w-3 animate-spin" />,
  failed: <X className="h-3 w-3" />,
  stopped: <AlertTriangle className="h-3 w-3" />,
  retrying: <RotateCw className="h-3 w-3 animate-spin" />,
  pending: <Circle className="h-2.5 w-2.5" />,
  skipped: <MinusCircle className="h-3 w-3" />,
};
const STYLE: Record<StageStatus, string> = {
  done: "border-success/40 bg-success-soft text-success",
  current: "border-info bg-info-soft text-info",
  failed: "border-danger bg-danger-soft text-danger",
  stopped: "border-warning bg-warning-soft text-warning",
  retrying: "border-warning bg-warning-soft text-warning",
  pending: "border-border bg-muted text-muted-foreground",
  skipped: "border-dashed border-border bg-muted text-muted-foreground",
};

export function StageStepper({ job }: { job: Pick<JobDetail, "state" | "stage_durations" | "transitions"> }) {
  const stages = computeStages(job);
  return (
    <ol className="flex gap-1 overflow-x-auto pb-1" aria-label="Pipeline stages">
      {stages.map((s, i) => (
        <li key={s.state} data-stage={s.state} data-stage-status={s.status} aria-current={s.status === "current" ? "step" : undefined} className="flex min-w-[96px] flex-1 flex-col gap-1">
          <div className="flex items-center gap-1">
            <span className={cn("flex h-5 w-5 shrink-0 items-center justify-center rounded-full border", STYLE[s.status])}>{ICON[s.status]}</span>
            <span className={cn("h-px flex-1", i === stages.length - 1 ? "bg-transparent" : s.status === "done" ? "bg-success/40" : "bg-border")} />
          </div>
          <span className={cn("text-[11px] leading-tight", s.status === "pending" || s.status === "skipped" ? "text-muted-foreground" : "font-medium")}>{humanize(s.state)}</span>
          <span className="text-[11px] text-muted-foreground">{s.duration !== null ? formatDuration(s.duration) : s.status === "skipped" ? "skipped" : " "}</span>
        </li>
      ))}
    </ol>
  );
}

import { AlertTriangle, Check, CircleDashed, Loader2, RotateCw, Recycle, X } from "lucide-react";
import type { ExecutionDetail, ExecutionStage, Resource, StageName } from "@/api/types";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Pill } from "@/components/status";
import { ProgressBar } from "@/components/progress";
import { formatBytes, formatDuration, humanize } from "@/lib/format";
import { cn } from "@/lib/utils";

export const STAGE_LABEL: Record<StageName, string> = {
  preflight: "Preflight",
  lock: "Backup lock",
  generate: "Application backup",
  artifacts: "Artifact discovery & staging",
  config: "Configuration capture",
  transfer: "Transfer",
  verify: "Integrity verification",
  commit: "Storage commit",
  cleanup: "Safe cleanup",
};

export type Display = { key: "completed" | "reused" | "running" | "retrying" | "failed" | "cancelled" | "pending"; label: string };

/** What to show for a stage. "Retrying" only while the job can still continue; a failed stage of a finished job is just failed. */
export function stageDisplay(s: ExecutionStage, jobActive: boolean): Display {
  if (s.status === "completed") return s.reused ? { key: "reused", label: "Reused" } : { key: "completed", label: "Completed" };
  if (s.status === "running") return s.attempts > 1 ? { key: "retrying", label: `Retrying (attempt ${s.attempts})` } : { key: "running", label: "Running" };
  if (s.status === "failed") return s.error?.transient && jobActive ? { key: "retrying", label: "Retrying" } : { key: "failed", label: "Failed" };
  if (s.status === "cancelled") return { key: "cancelled", label: "Cancelled" };
  return { key: "pending", label: "Pending" };
}

const ICON: Record<Display["key"], React.ReactNode> = {
  completed: <Check className="h-3 w-3" />,
  reused: <Recycle className="h-3 w-3" />,
  running: <Loader2 className="h-3 w-3 animate-spin" />,
  retrying: <RotateCw className="h-3 w-3 animate-spin" />,
  failed: <X className="h-3 w-3" />,
  cancelled: <AlertTriangle className="h-3 w-3" />,
  pending: <CircleDashed className="h-3 w-3" />,
};
const TONE: Record<Display["key"], string> = {
  completed: "border-success/40 bg-success-soft text-success",
  reused: "border-info/40 bg-info-soft text-info",
  running: "border-info bg-info-soft text-info",
  retrying: "border-warning bg-warning-soft text-warning",
  failed: "border-danger bg-danger-soft text-danger",
  cancelled: "border-warning bg-warning-soft text-warning",
  pending: "border-border bg-muted text-muted-foreground",
};

const REMOTE: Record<ExecutionDetail["remote"]["state"], string> = {
  not_started: "Not started",
  running: "Running on the host",
  finished: "Finished",
  reused: "Finished earlier, reused (not generated again)",
  failed: "Failed",
  unknown: "State unknown: no second backup is started",
};

export function ExecutionTimeline({ execution, jobActive, resources = [] }: { execution: ExecutionDetail; jobActive: boolean; resources?: Resource[] }) {
  const transfer = resources.filter((r) => r.kind === "application" || r.kind === "appconfig");
  const done = transfer.reduce((n, r) => n + (r.bytes_done ?? 0), 0);
  const totals = transfer.map((r) => r.bytes_total);
  const total = totals.length > 0 && totals.every((t) => t != null) ? totals.reduce<number>((n, t) => n + (t ?? 0), 0) : null;
  return (
    <Card data-testid="execution-timeline">
      <CardHeader>
        <CardTitle>Backup execution</CardTitle>
        <div className="flex flex-wrap items-center gap-1.5">
          {execution.application.version && <Pill>{execution.application.edition ? `${String(execution.application.edition).toUpperCase()} ` : ""}{execution.application.version}</Pill>}
          <Pill tone={execution.remote.state === "unknown" || execution.remote.state === "failed" ? "danger" : "neutral"}>Application backup: {REMOTE[execution.remote.state]}</Pill>
          <Pill>generated {execution.remote.generation_runs}×</Pill>
        </div>
      </CardHeader>
      <CardContent className="space-y-2">
        <ol className="divide-y rounded-md border" aria-label="Execution stages">
          {execution.stages.map((s) => {
            const d = stageDisplay(s, jobActive);
            return (
              <li key={s.name} data-stage={s.name} data-display={d.key} className="flex flex-wrap items-start gap-x-3 gap-y-1 px-2.5 py-1.5">
                <span className={cn("mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded-full border", TONE[d.key])}>{ICON[d.key]}</span>
                <div className="min-w-0 flex-1">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className={cn("font-medium", d.key === "pending" && "text-muted-foreground")}>{STAGE_LABEL[s.name]}</span>
                    <span className="text-xs text-muted-foreground">{d.label}</span>
                    {s.attempts > 1 && d.key !== "retrying" && <Pill tone="warning">{s.attempts} attempts</Pill>}
                    {s.reuse_count > 0 && d.key !== "reused" && <Pill tone="info">reused ×{s.reuse_count}</Pill>}
                  </div>
                  {s.retry_reason && (d.key === "retrying" || s.attempts > 1) && <p className="break-words text-xs text-warning">Retry reason: {s.retry_reason}</p>}
                  {s.error?.message && d.key === "failed" && <p className="break-words text-xs text-danger">{s.error.message}</p>}
                  {s.name === "transfer" && transfer.length > 0 && (d.key === "running" || d.key === "retrying") && (
                    <div className="mt-1">
                      <ProgressBar done={done} total={total} active label="Transfer progress" />
                      <p className="text-xs text-muted-foreground">{formatBytes(done)}{total ? ` / ${formatBytes(total)}` : ""}</p>
                    </div>
                  )}
                  {s.name === "generate" && d.key === "running" && <p className="text-xs text-muted-foreground">GitLab does not report progress for its backup; only elapsed time is shown.</p>}
                </div>
                <span className="w-16 shrink-0 text-right text-xs tabular-nums text-muted-foreground">{s.duration_s != null ? formatDuration(s.duration_s) : ""}</span>
              </li>
            );
          })}
        </ol>
        {(execution.components ?? []).length > 0 && (
          <table className="w-full text-xs" aria-label="Databases">
            <thead><tr className="text-left text-muted-foreground"><th className="py-1">Database</th><th>Dump</th><th>Size</th><th>Transfer</th><th>pg_dump runs</th></tr></thead>
            <tbody>
              {(execution.components ?? []).map((c) => (
                <tr key={`${c.kind}:${c.name}`} data-testid="execution-component" className="border-t align-top">
                  <td className="py-1 font-mono">{c.kind === "globals" ? "globals (roles)" : c.name}</td>
                  <td><Pill tone={c.generation === "generated" ? "success" : c.generation === "failed" ? "danger" : c.generation === "generating" ? "info" : "neutral"}>{c.generation ?? "pending"}</Pill></td>
                  <td>{c.dump_bytes != null ? formatBytes(c.dump_bytes) : "—"}{c.db_size_bytes != null && <span className="text-muted-foreground"> of {formatBytes(c.db_size_bytes)}</span>}</td>
                  <td><Pill tone={c.transfer === "completed" ? "success" : c.transfer === "failed" ? "danger" : "neutral"}>{c.transfer}</Pill></td>
                  <td>{c.pg_dump_runs}{c.error && <span className="block break-words text-danger">{"message" in c.error ? c.error.message : "reason" in c.error ? c.error.reason : ""}</span>}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {execution.artifacts.length > 0 && (
          <ul className="flex flex-wrap gap-2 text-xs" aria-label="Artifacts">
            {execution.artifacts.map((a) => (
              <li key={a.name} className="rounded border px-2 py-1">
                <span className="font-mono">{a.name}</span> · {formatBytes(a.size)}
                {a.sensitive && <Pill tone="warning" className="ml-1">contains secrets</Pill>}
                <span className="ml-1 text-muted-foreground">sha256 {a.sha256.slice(0, 12)}…</span>
              </li>
            ))}
          </ul>
        )}
        <p className="text-xs text-muted-foreground">Status {humanize(execution.status)}. A retry resumes at the first unfinished stage; stages shown as Reused are not run again.</p>
      </CardContent>
    </Card>
  );
}

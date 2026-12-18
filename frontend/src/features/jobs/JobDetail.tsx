import * as React from "react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { Ban, Camera, CheckCircle2, RotateCw, XCircle, ArrowLeft } from "lucide-react";
import { cancelJob, isActiveState, retryJob, useExecution, useJob } from "@/api/queries";
import type { JobDetail as JobDetailT, Resource, RetentionJobResult } from "@/api/types";
import { useAuth } from "@/lib/auth";
import { useJobStream, type StreamEvent } from "@/hooks/useJobStream";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { PageHeader } from "@/components/page-header";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Button } from "@/components/ui/button";
import { StatusBadge, Pill, verifyDescriptor, Chip } from "@/components/status";
import { ProgressBar } from "@/components/progress";
import { ErrorPanel } from "@/components/error-panel";
import { CopyButton } from "@/components/copy-button";
import { ConfirmDialog } from "@/components/confirm-dialog";
import { DefaultSkeleton } from "@/components/query-state";
import { Time } from "@/components/time";
import { useToast } from "@/components/ui/toast";
import { ApiError } from "@/api/client";
import { formatBytes, formatDuration, humanize, parseDate, shortId } from "@/lib/format";
import { StageStepper } from "./StageStepper";
import { JobOverview } from "./JobOverview";
import { LogViewer } from "./LogViewer";
import { RetentionSummary } from "./RetentionSummary";
import { ExecutionTimeline } from "@/features/applications/ExecutionTimeline";

const RETRYABLE = ["FAILED", "QUARANTINED", "INTERRUPTED", "CANCELLED"];

function useElapsed(job: JobDetailT | undefined): number | null {
  const [now, setNow] = React.useState(() => Date.now());
  const running = !!job && !job.finished_at && !!job.started_at && isActiveState(job.state);
  React.useEffect(() => {
    if (!running) return;
    const t = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(t);
  }, [running]);
  if (!job) return null;
  if (running) {
    const s = parseDate(job.started_at);
    return s ? Math.max(0, (now - s.getTime()) / 1000) : job.elapsed_seconds;
  }
  return job.elapsed_seconds;
}

export default function JobDetailView() {
  const { id } = useParams();
  const navigate = useNavigate();
  const qc = useQueryClient();
  const { can } = useAuth();
  const { toast } = useToast();
  const q = useJob(id);
  const execQ = useExecution(id, !!q.data && (isActiveState(q.data.state) || q.data.state === "INTERRUPTED"));
  const [confirmCancel, setConfirmCancel] = React.useState(false);
  useDocumentTitle(id ? `Job ${shortId(id)}` : "Job");

  const onEvent = React.useCallback(
    (e: StreamEvent) => {
      if (e.name === "state" || e.name === "end") void qc.invalidateQueries({ queryKey: ["job", id] });
    },
    [qc, id],
  );
  const stream = useJobStream(id, onEvent);

  const cancel = useMutation({
    mutationFn: () => cancelJob(id!),
    onSuccess: () => {
      setConfirmCancel(false);
      toast({ title: "Cancellation requested", description: "The job stops at the next safe point." });
      void qc.invalidateQueries({ queryKey: ["job", id] });
    },
    onError: (e) => {
      setConfirmCancel(false);
      toast({ variant: "error", title: "Could not cancel job", description: e instanceof ApiError ? `${e.message}${e.correlationId ? ` (ref ${e.correlationId})` : ""}` : String(e) });
    },
  });
  const retry = useMutation({
    mutationFn: () => retryJob(id!),
    onSuccess: (j) => {
      void qc.invalidateQueries({ queryKey: ["jobs"] });
      navigate(`/jobs/${j.id}`);
    },
    onError: (e) => toast({ variant: "error", title: "Could not retry job", description: e instanceof ApiError ? `${e.message}${e.correlationId ? ` (ref ${e.correlationId})` : ""}` : String(e) }),
  });

  const elapsed = useElapsed(q.data);
  if (q.isPending) return <DefaultSkeleton rows={6} />;
  if (q.isError) return <ErrorPanel error={q.error} onRetry={() => void q.refetch()} />;

  const base = q.data;
  const s = stream.snapshot;
  // live snapshot from the stream overrides polled values until the next refetch
  const job: JobDetailT = s && (isActiveState(base.state) || s.state !== base.state) ? { ...base, state: (s.state as JobDetailT["state"]) ?? base.state, bytes_done: s.bytes_done ?? base.bytes_done, bytes_total: s.bytes_total !== undefined ? s.bytes_total : base.bytes_total, speed_bps: s.speed_bps !== undefined ? s.speed_bps : base.speed_bps } : base;
  const active = isActiveState(job.state);
  const checks = job.result?.checks;
  const err = job.error;

  return (
    <div className="space-y-3">
      <Link to="/jobs" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground">
        <ArrowLeft className="h-3 w-3" /> Backup Jobs
      </Link>
      <PageHeader
        title={
          <span className="flex flex-wrap items-center gap-2">
            {humanize(job.kind)} · {job.source_id}
            <StatusBadge kind="job" value={job.state} />
          </span>
        }
        description={
          <span className="flex flex-wrap items-center gap-x-3 gap-y-0.5">
            <span className="inline-flex items-center gap-0.5 font-mono">
              {job.id}
              <CopyButton value={job.id} label="Copy job ID" />
            </span>
            <span>Trigger: {job.trigger}</span>
            {job.requested_by && <span>By {job.requested_by}</span>}
            <span>Started <Time value={job.started_at ?? job.created_at} /></span>
            {job.cancel_requested && active && <Pill tone="warning">Cancel requested</Pill>}
          </span>
        }
        actions={
          <>
            {active && can("operator") && (
              <Button variant="outline" onClick={() => setConfirmCancel(true)} disabled={job.cancel_requested}>
                <Ban /> Cancel job
              </Button>
            )}
            {RETRYABLE.includes(job.state) && can("operator") && (
              <Button onClick={() => retry.mutate()} disabled={retry.isPending}>
                <RotateCw /> Retry
              </Button>
            )}
            {job.snapshot_id && (
              <Button variant="outline" asChild>
                <Link to={`/snapshots/${job.snapshot_id}`}>
                  <Camera /> Snapshot
                </Link>
              </Button>
            )}
          </>
        }
      />

      {err && (
        <div role="alert" className="rounded-md border border-danger/40 bg-danger-soft p-3" data-testid="job-error">
          <p className="font-medium text-danger">{String(err.message ?? err.error ?? "Job failed")}</p>
          <dl className="mt-1 grid gap-x-4 text-xs sm:grid-cols-2">
            {Object.entries(err)
              .filter(([k]) => k !== "message")
              .map(([k, v]) => (
                <div key={k} className="flex gap-1">
                  <dt className="text-muted-foreground">{k}:</dt>
                  <dd className="min-w-0 break-words font-mono">{typeof v === "string" ? v : JSON.stringify(v)}</dd>
                </div>
              ))}
          </dl>
          <CopyButton value={JSON.stringify(err, null, 2)} label="Copy error details" />
        </div>
      )}
      {job.warnings.length > 0 && (
        <div className="rounded-md border border-warning/40 bg-warning-soft p-3 text-xs" role="status">
          <p className="mb-1 font-medium text-warning">Warnings ({job.warnings.length})</p>
          <ul className="list-disc space-y-0.5 pl-4">
            {job.warnings.map((w, i) => (
              <li key={i}>{w}</li>
            ))}
          </ul>
        </div>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Progress</CardTitle>
          {job.deferral_reason && <Pill tone="warning">Deferred: {job.deferral_reason}</Pill>}
          {job.state === "RETRYING" && <Pill tone="warning">Retrying (attempt {job.attempt})</Pill>}
        </CardHeader>
        <CardContent className="space-y-4">
          <StageStepper job={job} />
          <JobOverview job={job} elapsedSeconds={elapsed} />
          {job.finished_at && (
            <p className="text-xs text-muted-foreground">
              Finished <Time value={job.finished_at} /> · total {formatDuration(job.elapsed_seconds)}
              {job.size_bytes !== null && ` · ${formatBytes(job.size_bytes)} stored`}
            </p>
          )}
        </CardContent>
      </Card>

      {execQ.data && <ExecutionTimeline execution={execQ.data} jobActive={active} resources={job.resources} />}

      {job.kind === "retention" && job.state !== "FAILED" && Array.isArray((job.result as { removed?: unknown } | null)?.removed) && <RetentionSummary result={job.result as unknown as RetentionJobResult} />}

      {checks && checks.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Connection test</CardTitle>
            <Pill tone={job.result?.ok ? "success" : "danger"}>{job.result?.ok ? "All required checks passed" : "Checks failed"}</Pill>
          </CardHeader>
          <CardContent>
            <ul className="divide-y" aria-label="Connection checks">
              {checks.map((c) => (
                <li key={c.name} className="flex items-start gap-2 py-1.5">
                  {c.ok ? <CheckCircle2 className="mt-0.5 h-4 w-4 text-success" aria-label="ok" /> : <XCircle className={`mt-0.5 h-4 w-4 ${c.severity === "warning" ? "text-warning" : "text-danger"}`} aria-label="failed" />}
                  <div className="min-w-0">
                    <p className="font-medium">{c.name}</p>
                    <p className="break-words text-xs text-muted-foreground">{c.detail}</p>
                  </div>
                </li>
              ))}
            </ul>
          </CardContent>
        </Card>
      )}

      {job.resources.length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Resources &amp; verification</CardTitle>
          </CardHeader>
          <CardContent className="space-y-3">
            <ResourceList resources={job.resources} active={active} />
          </CardContent>
        </Card>
      )}

      {Object.keys(job.stage_durations).length > 0 && (
        <Card>
          <CardHeader>
            <CardTitle>Stage durations</CardTitle>
            <span className="text-xs text-muted-foreground">Config revision {job.config_revision}</span>
          </CardHeader>
          <CardContent>
            <dl className="grid grid-cols-2 gap-2 text-xs sm:grid-cols-4 lg:grid-cols-6">
              {Object.entries(job.stage_durations).map(([k, v]) => (
                <div key={k}>
                  <dt className="text-muted-foreground">{humanize(k)}</dt>
                  <dd className="font-medium tabular-nums">{formatDuration(v)}</dd>
                </div>
              ))}
            </dl>
          </CardContent>
        </Card>
      )}

      <Card>
        <CardHeader>
          <CardTitle>Live log</CardTitle>
        </CardHeader>
        <CardContent>
          <LogViewer logs={stream.logs} status={stream.status} />
        </CardContent>
      </Card>

      <ConfirmDialog open={confirmCancel} onOpenChange={setConfirmCancel} title="Cancel this job?" description="The job stops at the next safe point. Partial staging data is discarded; no snapshot is published." confirmLabel="Cancel job" destructive loading={cancel.isPending} onConfirm={() => cancel.mutate()} />
    </div>
  );
}

const LEVELS: { key: "transfer" | "sha256" | "archive" | "restore" | "application"; label: string }[] = [
  { key: "transfer", label: "Transfer" },
  { key: "sha256", label: "SHA-256" },
  { key: "archive", label: "Archive" },
  { key: "restore", label: "Restore" },
  { key: "application", label: "Application" },
];

export function ResourceList({ resources, active }: { resources: Resource[]; active: boolean }) {
  return (
    <ul className="divide-y">
      {resources.map((r) => {
        const running = active && !["done", "completed", "passed", "failed"].includes(r.status);
        return (
          <li key={`${r.kind}:${r.name}`} className="space-y-1.5 py-2 first:pt-0 last:pb-0" data-testid="resource-row">
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-medium">{r.name}</span>
              <Pill>{r.kind}</Pill>
              {!r.required && <Pill>optional</Pill>}
              <Pill tone={r.status === "failed" ? "danger" : "neutral"}>{humanize(r.status)}</Pill>
              <span className="ml-auto text-xs tabular-nums text-muted-foreground">
                {formatBytes(r.bytes_done)}
                {r.bytes_total ? ` / ${formatBytes(r.bytes_total)}` : ""}
                {r.files_total !== null && ` · ${r.files_total} files`}
              </span>
            </div>
            <ProgressBar done={r.bytes_done} total={r.bytes_total} active={running} label={`${r.name} progress`} />
            <div className="flex flex-wrap gap-1">
              {LEVELS.map((l) => (
                <Chip key={l.key} d={{ ...verifyDescriptor(r[l.key]), label: `${l.label}: ${verifyDescriptor(r[l.key]).label}` }} />
              ))}
            </div>
          </li>
        );
      })}
    </ul>
  );
}

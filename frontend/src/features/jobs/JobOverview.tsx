import { ProgressBar } from "@/components/progress";
import { formatBytes, formatDuration, formatSpeed, percent } from "@/lib/format";
import { isActiveState } from "@/api/queries";

export interface OverviewJob {
  state: string;
  bytes_done: number;
  bytes_total: number | null;
  speed_bps: number | null;
  eta_seconds: number | null;
  attempt: number;
  retry_count: number;
}

/** Overall progress: determinate only when bytes_total is known; ETA only when the API provides eta_seconds. */
export function JobOverview({ job, elapsedSeconds }: { job: OverviewJob; elapsedSeconds: number | null }) {
  const active = isActiveState(job.state);
  const pct = percent(job.bytes_done, job.bytes_total);
  const showEta = active && job.eta_seconds !== null && job.eta_seconds !== undefined;
  return (
    <div className="space-y-2">
      <ProgressBar done={job.bytes_done} total={job.bytes_total} active={active} label="Overall progress" />
      <dl className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs sm:grid-cols-5">
        <Item label="Transferred">
          {formatBytes(job.bytes_done)}
          {job.bytes_total ? ` / ${formatBytes(job.bytes_total)}` : " (total unknown)"}
        </Item>
        <Item label="Progress">{pct === null ? "—" : `${pct.toFixed(1)}%`}</Item>
        <Item label="Speed">{active ? formatSpeed(job.speed_bps) : "—"}</Item>
        <Item label="Elapsed">{formatDuration(elapsedSeconds)}</Item>
        {showEta && <Item label="ETA">{formatDuration(job.eta_seconds)}</Item>}
        <Item label="Attempt">
          {job.attempt}
          {job.retry_count > 0 ? ` (${job.retry_count} ${job.retry_count === 1 ? "retry" : "retries"})` : ""}
        </Item>
      </dl>
    </div>
  );
}

function Item({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div>
      <dt className="text-muted-foreground">{label}</dt>
      <dd className="font-medium tabular-nums">{children}</dd>
    </div>
  );
}

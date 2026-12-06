import { Link } from "react-router-dom";
import type { RetentionJobResult } from "@/api/types";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Pill } from "@/components/status";
import { Time } from "@/components/time";
import { formatBytes } from "@/lib/format";

/** Retention is maintenance: its completion says nothing about whether a new backup was made. */
export function RetentionSummary({ result }: { result: RetentionJobResult }) {
  const removed = result.removed_details ?? result.removed.map((id) => ({ id, created_at: "", logical_size: 0, only_copy: false }));
  const prev = result.preceding_backup;
  const onlyCopies = removed.filter((r) => r.only_copy).length;
  return (
    <Card data-testid="retention-summary">
      <CardHeader>
        <CardTitle>Retention result</CardTitle>
        <Pill tone="info">maintenance</Pill>
      </CardHeader>
      <CardContent className="space-y-3 text-xs">
        <p className="rounded-md border bg-muted/50 p-2 text-muted-foreground">
          This job only expires old snapshots. It did not create a backup; completing it does not mean a new backup exists.
        </p>
        <dl className="grid gap-x-6 gap-y-2 sm:grid-cols-2 lg:grid-cols-4">
          <div><dt className="text-muted-foreground">Snapshots expired</dt><dd className="font-medium">{removed.length}</dd></div>
          <div><dt className="text-muted-foreground">Snapshots kept</dt><dd className="font-medium">{result.kept}</dd></div>
          <div><dt className="text-muted-foreground">Logical size removed</dt><dd className="font-medium">{formatBytes(result.reclaimed_logical_bytes ?? 0)}</dd></div>
          <div><dt className="text-muted-foreground">Repository pruned</dt><dd className="font-medium">{result.pruned ? "yes" : "no"}</dd></div>
        </dl>
        <div>
          <h2 className="mb-1">Backup this followed</h2>
          {prev ? (
            <p>
              <Link className="font-mono text-primary hover:underline" to={`/jobs/${prev.job_id}`}>{prev.job_id}</Link> · {prev.trigger} · {prev.state.toLowerCase().replaceAll("_", " ")}
              {prev.finished_at && <> · <Time value={prev.finished_at} /></>}
              {prev.snapshot_id && <> · <Link className="text-primary hover:underline" to={`/snapshots/${prev.snapshot_id}`}>snapshot</Link></>}
            </p>
          ) : <p className="text-warning">No successful backup of this source was found.</p>}
        </div>
        {onlyCopies > 0 && <p role="alert" className="font-medium text-danger">{onlyCopies} expired snapshot(s) had no offsite copy: those points in time are gone.</p>}
        {removed.length > 0 && (
          <ul className="max-h-48 divide-y overflow-auto rounded-md border" aria-label="Expired snapshots">
            {removed.map((r) => (
              <li key={r.id} className="flex items-center justify-between gap-2 px-2 py-1">
                <span className="break-all font-mono">{r.id}</span>
                <span className="text-muted-foreground">{r.created_at && <Time value={r.created_at} />} {formatBytes(r.logical_size)}</span>
              </li>
            ))}
          </ul>
        )}
      </CardContent>
    </Card>
  );
}

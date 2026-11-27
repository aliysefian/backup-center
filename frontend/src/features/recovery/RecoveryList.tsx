import { Link } from "react-router-dom";
import { useRecovery } from "@/api/queries";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { DefaultSkeleton } from "@/components/query-state";
import { ErrorPanel } from "@/components/error-panel";
import { EmptyState } from "@/components/empty-state";
import { Pill } from "@/components/status";
import { Time } from "@/components/time";
import { humanize, shortId } from "@/lib/format";
import { History } from "lucide-react";

export function RecoveryList() {
  const q = useRecovery();
  return (
    <Card>
      <CardHeader>
        <CardTitle>Recovery requests</CardTitle>
      </CardHeader>
      {q.isPending ? (
        <div className="p-3"><DefaultSkeleton rows={3} /></div>
      ) : q.isError ? (
        <div className="p-3"><ErrorPanel error={q.error} onRetry={() => void q.refetch()} /></div>
      ) : q.data.items.length === 0 ? (
        <EmptyState icon={History} title="No recovery requests yet" description="Exports and restore tests you start will be listed here." />
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Created</TableHead><TableHead>Mode</TableHead><TableHead>Status</TableHead><TableHead>Snapshot</TableHead>
              <TableHead>Resources</TableHead><TableHead>Requested by</TableHead><TableHead>Job</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {q.data.items.map((r) => (
              <TableRow key={r.id}>
                <TableCell><Time value={r.created_at} /></TableCell>
                <TableCell>{humanize(r.mode)}</TableCell>
                <TableCell><Pill tone={r.status === "failed" ? "danger" : r.status === "completed" || r.status === "done" ? "success" : "neutral"}>{humanize(r.status)}</Pill></TableCell>
                <TableCell><Link className="font-mono text-primary hover:underline" to={`/snapshots/${r.snapshot_id}`}>{shortId(r.snapshot_id)}</Link></TableCell>
                <TableCell className="max-w-[16rem] truncate" title={r.resources.join(", ")}>{r.resources.length ? r.resources.join(", ") : "Entire snapshot"}</TableCell>
                <TableCell>{r.requested_by ?? "—"}</TableCell>
                <TableCell>{r.job_id ? <Link className="font-mono text-primary hover:underline" to={`/jobs/${r.job_id}`}>{shortId(r.job_id)}</Link> : "—"}</TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </Card>
  );
}

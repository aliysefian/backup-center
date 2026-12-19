import { Link, useParams } from "react-router-dom";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Download, RotateCw, Search } from "lucide-react";
import { exportDiscoverSource, exportImportSource, retryExport, useExportSource } from "@/api/queries";
import { useAuth } from "@/lib/auth";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Chip, Pill, StatusBadge } from "@/components/status";
import { ErrorPanel } from "@/components/error-panel";
import { QueryState } from "@/components/query-state";
import { Time } from "@/components/time";
import { ConsistencyChip, VerificationClassChip } from "@/features/applications/classes";
import { CATALOG, EvaluationChips } from "@/features/export/status";
import { OffsiteCard } from "@/features/export/OffsiteCard";
import { formatBytes, humanize } from "@/lib/format";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export default function ExportSourcePage() {
  const { sourceId } = useParams();
  useDocumentTitle("Export source");
  const { can } = useAuth();
  const qc = useQueryClient();
  const q = useExportSource(sourceId);
  const refresh = () => { void qc.invalidateQueries({ queryKey: ["export-source", sourceId] }); void qc.invalidateQueries({ queryKey: ["export-servers"] }); };
  const imp = useMutation({ mutationFn: () => exportImportSource(sourceId!), onSuccess: refresh });
  const disc = useMutation({ mutationFn: () => exportDiscoverSource(sourceId!), onSuccess: refresh });
  const retry = useMutation({ mutationFn: (id: string) => retryExport(id), onSuccess: refresh });
  return (
    <div className="space-y-3">
      <Link to="/export" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"><ArrowLeft className="h-3 w-3" /> Read-only exports</Link>
      <QueryState q={q}>
        {(d) => (
          <>
            <PageHeader
              title={<span className="flex flex-wrap items-center gap-2">{d.export_source_id} <Pill>{humanize(d.provider ?? "")}</Pill></span>}
              description={<>{d.note} <EvaluationChips ev={d.evaluation} /></>}
              actions={<>
                {can("operator") && <Button variant="outline" disabled={disc.isPending} onClick={() => disc.mutate()}><Search /> Discover exports</Button>}
                {can("operator") && <Button disabled={imp.isPending || d.evaluation.pending === 0} title={d.evaluation.pending === 0 ? "No completed export is waiting" : undefined} onClick={() => imp.mutate()}><Download /> Import available exports</Button>}
              </>}
            />
            {(imp.isError || disc.isError || retry.isError) && <ErrorPanel error={imp.error ?? disc.error ?? retry.error} compact />}
            <Card>
              <CardHeader><CardTitle>Generation (production) and import (Backup Center)</CardTitle></CardHeader>
              <CardContent className="grid gap-x-6 gap-y-1.5 text-xs sm:grid-cols-2">
                <div><span className="text-muted-foreground">Expected interval: </span>{d.producer_schedule ? `${d.producer_schedule.expected_interval_hours} h (${d.producer_schedule.on_calendar}), published by the server` : `${d.evaluation.expected_interval_hours} h (configured here)`}</div>
                <div><span className="text-muted-foreground">Last successful generation (reported): </span><Time value={d.producer_report?.last_success ?? null} /></div>
                <div><span className="text-muted-foreground">Last export published: </span><Time value={d.evaluation.last_export_at} /></div>
                <div><span className="text-muted-foreground">Last successful import: </span><Time value={d.last_snapshot?.created_at ?? null} /></div>
                <div><span className="text-muted-foreground">Latest artifact size: </span>{d.latest_export ? formatBytes(d.latest_export.size_bytes) : "—"}</div>
                <div><span className="text-muted-foreground">Pending / failed: </span>{d.evaluation.pending} / {d.evaluation.failed}</div>
                {d.producer_report?.last_failure_category && d.producer_report.last_status === "failed" && <div className="col-span-full text-danger">Server reports its last backup failed: {d.producer_report.last_failure_category}</div>}
                {d.last_snapshot && <div className="col-span-full flex flex-wrap items-center gap-2"><span className="text-muted-foreground">Newest snapshot: </span><Link className="text-primary underline" to={`/snapshots/${d.last_snapshot.id}`}>open</Link><ConsistencyChip value={d.last_snapshot.consistency_class} /><VerificationClassChip value={d.last_snapshot.verification_class} /></div>}
              </CardContent>
            </Card>
            <Card>
              <CardHeader><CardTitle>Published exports</CardTitle></CardHeader>
              <CardContent className="p-0">
                <Table>
                  <TableHeader><TableRow><TableHead>Export</TableHead><TableHead>Completed on the server</TableHead><TableHead>Size</TableHead><TableHead>State</TableHead><TableHead>Snapshot</TableHead><TableHead /></TableRow></TableHeader>
                  <TableBody>
                    {d.catalog.length === 0 && <TableRow><TableCell colSpan={6} className="text-muted-foreground">Nothing published yet.</TableCell></TableRow>}
                    {d.catalog.map((r) => (
                      <TableRow key={r.id} data-testid="export-row">
                        <TableCell className="font-mono text-[11px]">{r.export_id}</TableCell>
                        <TableCell><Time value={r.completed_at} /></TableCell>
                        <TableCell>{formatBytes(r.size_bytes)} · {r.artifacts} files</TableCell>
                        <TableCell><Chip d={CATALOG[r.state]} />{r.error && <span className="block break-words text-[11px] text-danger">{r.error_code}: {r.error}</span>}</TableCell>
                        <TableCell>{r.snapshot_id ? <Link className="text-primary underline" to={`/snapshots/${r.snapshot_id}`}>open</Link> : "—"}</TableCell>
                        <TableCell>{r.state === "failed" && can("operator") && <Button size="sm" variant="outline" disabled={retry.isPending} onClick={() => retry.mutate(r.id)}><RotateCw /> Retry download</Button>}</TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </CardContent>
            </Card>
            {d.export_source_id && <OffsiteCard sourceId={d.source_id} snapshotIds={d.snapshots.map((x) => x.id)} canAdmin={can("admin")} />}
            <Card>
              <CardHeader><CardTitle>Transfer history</CardTitle></CardHeader>
              <CardContent className="space-y-1 text-xs">
                {d.transfer_history.length === 0 && <p className="text-muted-foreground">No transfers yet.</p>}
                {d.transfer_history.map((j) => <div key={j.id} className="flex flex-wrap items-center gap-2"><Time value={j.created_at} /> <Link className="text-primary underline" to={`/jobs/${j.id}`}>{j.kind === "backup" ? "import" : "discovery"}</Link> <StatusBadge kind="job" value={j.state} /> <span className="text-muted-foreground">{j.trigger} · {formatBytes(j.bytes_done)}</span></div>)}
              </CardContent>
            </Card>
            <Card>
              <CardHeader><CardTitle>Imported snapshots: integrity and restore verification</CardTitle></CardHeader>
              <CardContent className="space-y-1 text-xs">
                {d.snapshots.length === 0 && <p className="text-muted-foreground">Nothing imported yet.</p>}
                {d.snapshots.map((x) => <div key={x.id} className="flex flex-wrap items-center gap-2"><Time value={x.created_at} /> <Link className="text-primary underline" to={`/snapshots/${x.id}`}>{formatBytes(x.size_bytes)}</Link> <ConsistencyChip value={x.consistency_class} /> <VerificationClassChip value={x.verification_class} /><span className="text-muted-foreground">restore test: {x.restore_test ?? "not tested"}</span></div>)}
                <p className="text-[11px] text-muted-foreground">Verifying an imported backup uses the snapshot page (structure check, and the isolated restore for PostgreSQL). If the producer encrypted the export, only ciphertext integrity can be verified here.</p>
              </CardContent>
            </Card>
          </>
        )}
      </QueryState>
    </div>
  );
}

import { Link, useParams } from "react-router-dom";
import { ArrowLeft, Database } from "lucide-react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import { patchResource, usePgInstance } from "@/api/queries";
import { useAuth } from "@/lib/auth";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Pill } from "@/components/status";
import { QueryState } from "@/components/query-state";
import { Time } from "@/components/time";
import { VerificationClassChip } from "@/features/applications/classes";
import { CoverageChip, MethodText } from "@/features/infrastructure/coverage";
import { formatAge, formatBytes, formatDuration } from "@/lib/format";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

export function Trend({ items }: { items: { snapshot_id: string; at: string; size_bytes: number; duration_s: number | null; partial: boolean }[] }) {
  if (!items.length) return <p className="text-xs text-muted-foreground">No backups yet.</p>;
  const maxD = Math.max(1, ...items.map((i) => i.duration_s ?? 0));
  const maxS = Math.max(1, ...items.map((i) => i.size_bytes));
  return (
    <div className="grid gap-3 sm:grid-cols-2" aria-label="Backup trends">
      {([["Duration", (i: (typeof items)[number]) => i.duration_s ?? 0, maxD, (v: number) => formatDuration(v)], ["Size", (i: (typeof items)[number]) => i.size_bytes, maxS, (v: number) => formatBytes(v)]] as const).map(([label, val, max, fmt]) => (
        <div key={label}>
          <p className="mb-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{label} (measured, last {items.length} runs)</p>
          <ul className="flex h-12 items-end gap-1">
            {items.map((i) => <li key={i.snapshot_id} className="flex h-full flex-1 items-end" title={`${i.at}: ${fmt(val(i))}${i.partial ? " (partial)" : ""}`}><span className={`w-full rounded-sm ${i.partial ? "bg-warning/70" : "bg-primary/70"}`} style={{ height: `${Math.max(8, (val(i) / max) * 100)}%` }} /></li>)}
          </ul>
        </div>
      ))}
    </div>
  );
}

export default function PostgresInstancePage() {
  const { serverId, resourceId } = useParams();
  const { can } = useAuth();
  const qc = useQueryClient();
  const q = usePgInstance(resourceId);
  useDocumentTitle("PostgreSQL instance");
  const excl = useMutation({ mutationFn: (v: { id: string; excluded: boolean }) => patchResource(v.id, v.excluded), onSuccess: () => { void qc.invalidateQueries({ queryKey: ["pg-instance", resourceId] }); void qc.invalidateQueries({ queryKey: ["infra-summary"] }); } });
  return (
    <div className="space-y-3">
      <Link to="/infrastructure" className="inline-flex items-center gap-1 text-xs text-muted-foreground hover:text-foreground"><ArrowLeft className="h-3 w-3" /> Infrastructure</Link>
      <QueryState q={q}>
        {(d) => (
          <>
            <PageHeader
              title={<span className="flex flex-wrap items-center gap-2"><Database className="h-5 w-5" /> {d.name} <Pill tone={d.pg.status === "confirmed" ? "success" : "warning"}>{d.pg.status === "confirmed" ? "confirmed" : "suspected: no successful catalog query yet"}</Pill></span>}
              description={<>Server {serverId} · {d.compose ? `Compose ${d.compose.project}/${d.compose.service}` : "standalone container"} · container <code>{d.container}</code> · {d.state}</>}
              actions={can("admin") ? <Button asChild><Link to={`/sources/new/postgresql?server=${d.server_id}&instance=${encodeURIComponent(d.key)}`}>Configure logical backup</Link></Button> : undefined}
            />
            <Card>
              <CardContent>
                <dl className="grid gap-x-6 gap-y-2 text-xs sm:grid-cols-3 lg:grid-cols-6">
                  <div><dt className="text-muted-foreground">Version</dt><dd className="font-medium">{String(d.pg.server_version ?? "unknown").split(",")[0]}</dd></div>
                  <div><dt className="text-muted-foreground">Databases</dt><dd className="font-medium">{d.totals.databases} · {formatBytes(d.totals.size_bytes)}</dd></div>
                  <div><dt className="text-muted-foreground">Protected</dt><dd className="font-medium">{d.totals.protected} of {d.totals.databases}</dd></div>
                  <div><dt className="text-muted-foreground">Last successful backup</dt><dd className="font-medium"><Time value={d.last_successful_backup} /></dd></div>
                  <div><dt className="text-muted-foreground">Next scheduled backup</dt><dd className="font-medium"><Time value={d.next_run_at} /></dd></div>
                  <div><dt className="text-muted-foreground">Coverage</dt><dd><CoverageChip coverage={d.coverage} /></dd></div>
                </dl>
                {d.sources.length > 0 && <p className="mt-2 text-xs text-muted-foreground">Backup sources: {d.sources.map((s) => <Link key={s} className="mr-2 text-primary underline" to="/sources">{s}</Link>)}</p>}
                {d.tools && <p className="mt-1 text-[11px] text-muted-foreground">Client tools in the container: {Object.entries(d.tools).map(([k, v]) => `${k} (${v})`).join(", ") || "none found"}. Backup Center never installs packages in production containers.</p>}
              </CardContent>
            </Card>
            <Card>
              <CardHeader><CardTitle>Databases</CardTitle></CardHeader>
              <CardContent className="p-0">
                {d.databases.length === 0 ? <p className="p-3 text-xs text-muted-foreground">No databases were discovered. They are read with a read-only catalog query once a backup source with credentials exists (the wizard's discovery step).</p> : (
                  <Table>
                    <TableHeader><TableRow><TableHead>Database</TableHead><TableHead>Size</TableHead><TableHead>Owner</TableHead><TableHead>Backup policy</TableHead><TableHead>Last backup</TableHead><TableHead>Verification</TableHead><TableHead>Backup readiness</TableHead><TableHead className="text-right">Actions</TableHead></TableRow></TableHeader>
                    <TableBody>
                      {d.databases.map((x) => (
                        <TableRow key={x.id} data-testid="pg-db-row" className={x.status === "missing" ? "opacity-60" : ""}>
                          <TableCell className="font-medium">{x.name}{x.status === "missing" && <Pill tone="warning" className="ml-1">dropped</Pill>}</TableCell>
                          <TableCell>{x.size_bytes != null ? formatBytes(x.size_bytes) : "—"}</TableCell>
                          <TableCell>{x.owner}</TableCell>
                          <TableCell><CoverageChip coverage={x.excluded ? { status: "excluded", method: null, by: [], notes: [] } : x.coverage} /><br /><MethodText coverage={x.coverage} /></TableCell>
                          <TableCell>{x.coverage?.last_backup_at ? <><Time value={x.coverage.last_backup_at} />{x.coverage.age_seconds != null && <span className="block text-[11px] text-muted-foreground">{formatAge(x.coverage.age_seconds)} old{x.coverage.stale ? " · stale" : ""}</span>}</> : "never"}</TableCell>
                          <TableCell><VerificationClassChip value={x.coverage?.verification_class} /></TableCell>
                          <TableCell>{x.backup_ready === true ? <Pill tone="success">complete</Pill> : x.backup_ready === false ? <Pill tone="danger" className="whitespace-normal">{(x.problems ?? []).join("; ")}</Pill> : <Pill>unknown</Pill>}</TableCell>
                          <TableCell className="text-right">{can("admin") && <Button size="sm" variant="ghost" disabled={excl.isPending} onClick={() => excl.mutate({ id: x.id, excluded: !x.excluded })}>{x.excluded ? "Include" : "Exclude"}</Button>}</TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                )}
              </CardContent>
            </Card>
            <Card><CardHeader><CardTitle>Backup history</CardTitle></CardHeader><CardContent><Trend items={d.trend} /></CardContent></Card>
          </>
        )}
      </QueryState>
    </div>
  );
}

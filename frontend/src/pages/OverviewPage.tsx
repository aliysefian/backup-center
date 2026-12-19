import { Link } from "react-router-dom";
import { AlertTriangle, Server } from "lucide-react";
import { useDashboard } from "@/api/queries";
import type { Dashboard, DashboardSource } from "@/api/types";
import { PageHeader } from "@/components/page-header";
import { RunBackupButton } from "@/components/run-backup";
import { QueryState } from "@/components/query-state";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Skeleton } from "@/components/ui/skeleton";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { StatusBadge, Pill } from "@/components/status";
import { Time } from "@/components/time";
import { EmptyState } from "@/components/empty-state";
import { ProgressBar } from "@/components/progress";
import { Heatmap } from "@/features/overview/heatmap";
import { formatAge, formatBytes, formatSpeed, shortId, formatDateTime } from "@/lib/format";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { useAuth } from "@/lib/auth";
import { Button } from "@/components/ui/button";

function Tile({ label, value, sub }: { label: string; value: React.ReactNode; sub?: React.ReactNode }) {
  return (
    <div className="rounded-lg border bg-card px-3 py-2">
      <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{label}</p>
      <p className="mt-0.5 text-base font-semibold leading-6">{value}</p>
      {sub && <p className="text-[11px] text-muted-foreground">{sub}</p>}
    </div>
  );
}

function newest(sources: DashboardSource[]): DashboardSource | null {
  const withBackup = sources.filter((s) => s.last_verified_at);
  if (!withBackup.length) return null;
  return withBackup.reduce((a, b) => ((a.last_verified_age_seconds ?? Infinity) <= (b.last_verified_age_seconds ?? Infinity) ? a : b));
}

function Summary({ d }: { d: Dashboard }) {
  const total = d.sources.length;
  const protectedN = d.sources.filter((s) => s.protection === "protected").length;
  const latest = newest(d.sources);
  const res = d.sources.reduce((a, s) => a + s.resources.databases + s.resources.directories, 0);
  const dbs = d.sources.reduce((a, s) => a + s.resources.databases, 0);
  return (
    <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">
      <Tile label="Protected sources" value={total === 0 ? "—" : `${protectedN} of ${total}`} sub={total === 0 ? "No sources configured" : protectedN === total ? "Fresh backup and restore test passed" : "Some sources are not proven recoverable"} />
      <Tile label="Last backup" value={latest ? formatAge(latest.last_verified_age_seconds) : "never"} sub={latest ? `${latest.name} · ${formatDateTime(latest.last_verified_at)}` : "No backup exists yet"} />
      <Tile label="Protected resources" value={res} sub={`${dbs} database${dbs === 1 ? "" : "s"}, ${res - dbs} director${res - dbs === 1 ? "y" : "ies"}`} />
      <Tile label="Active jobs" value={d.active_jobs.length} sub={d.active_jobs.length ? "Running now" : "Idle"} />
    </div>
  );
}

function SourcesCard({ d }: { d: Dashboard }) {
  return (
    <Card>
      <CardHeader>
        <CardTitle>Protection by source</CardTitle>
        <Link to="/sources" className="text-xs text-primary hover:underline">Manage sources</Link>
      </CardHeader>
      {d.sources.length === 0 ? (
        <EmptyState icon={Server} title="No sources yet" description="Add a source to start protecting a production server." action={<Button asChild size="sm" variant="outline"><Link to="/sources">Go to Sources</Link></Button>} />
      ) : (
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Source</TableHead>
              <TableHead>Protection</TableHead>
              <TableHead>Last backup</TableHead>
              <TableHead>Restore test</TableHead>
              <TableHead className="hidden xl:table-cell">Objectives</TableHead>
              <TableHead className="hidden md:table-cell">Next run</TableHead>
              <TableHead className="hidden lg:table-cell">Connection</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {d.sources.map((s) => (
              <TableRow key={s.id}>
                <TableCell className="font-medium">
                  {s.name}
                  {s.failing && s.last_failure && (
                    <Link to={`/jobs/${s.last_failure.job_id}`} className="ml-2 text-[11px] font-normal text-danger hover:underline">latest run failing</Link>
                  )}
                </TableCell>
                <TableCell>
                  <StatusBadge kind="protection" value={s.protection} />
                  {!!s.setup_issues?.length && <Link to="/sources" className="mt-0.5 block text-[11px] text-warning hover:underline" title={s.setup_issues.join(", ")}>{s.setup_issues.length} setup item(s) open</Link>}
                </TableCell>
                <TableCell>
                  {s.last_verified_at ? (
                    s.last_snapshot_id ? <Link to={`/snapshots/${s.last_snapshot_id}`} className="hover:underline" title={formatDateTime(s.last_verified_at)}>{formatAge(s.last_verified_age_seconds)}</Link> : formatAge(s.last_verified_age_seconds)
                  ) : <span className="text-muted-foreground">never</span>}
                  {s.last_snapshot && <div className="text-[11px] text-muted-foreground">{s.last_snapshot.file_count.toLocaleString()} files · {formatBytes(s.last_snapshot.logical_size)}</div>}
                </TableCell>
                <TableCell><StatusBadge kind="verify" value={s.restore_test_status} /></TableCell>
                <TableCell className="hidden xl:table-cell text-xs" data-testid={`objectives-${s.id}`}>
                  <div className={s.objectives.rpo_met ? "" : "text-danger"}>RPO {s.objectives.rpo_hours}h {s.objectives.rpo_met ? "met" : "missed"}</div>
                  <div className={s.objectives.rto_met === false ? "text-danger" : "text-muted-foreground"}>
                    {s.objectives.observed_rto_seconds == null ? "RTO not measured" : `RTO ${Math.round(s.objectives.observed_rto_seconds)}s${s.objectives.rto_minutes ? ` of ${s.objectives.rto_minutes}m` : ""}`}
                  </div>
                  <div className={s.last_drill?.status === "failed" ? "text-danger" : "text-muted-foreground"}>
                    {s.last_drill ? `Offsite drill ${s.last_drill.status}${s.last_drill.at ? ` · ${formatAge((Date.now() - new Date(s.last_drill.at).getTime()) / 1000)}` : ""}` : "No offsite drill yet"}
                  </div>
                </TableCell>
                <TableCell className="hidden md:table-cell">{s.next_run_at ? <Time value={s.next_run_at} /> : <span className="text-muted-foreground">not scheduled</span>}</TableCell>
                <TableCell className="hidden lg:table-cell"><StatusBadge kind="health" value={s.health} /></TableCell>
              </TableRow>
            ))}
          </TableBody>
        </Table>
      )}
    </Card>
  );
}

function StorageCard({ d }: { d: Dashboard }) {
  const s = d.storage;
  return (
    <Card>
      <CardHeader>
        <CardTitle>Storage</CardTitle>
        <Link to="/storage" className="text-xs text-primary hover:underline">Details</Link>
      </CardHeader>
      <CardContent className="space-y-2">
        {s.total === null || s.used === null || s.free === null ? (
          <p className="text-danger" role="alert">Storage is not readable. Check the backup mount.</p>
        ) : (
          <>
            <div className="flex items-baseline justify-between text-xs">
              <span>{formatBytes(s.used)} used of {formatBytes(s.total)}</span>
              <span className={s.ok ? "text-muted-foreground" : "font-medium text-warning"}>{formatBytes(s.free)} free</span>
            </div>
            <ProgressBar done={s.used} total={s.total} label="Filesystem utilisation" />
            {!s.ok && <p className="flex items-center gap-1 text-xs text-warning"><AlertTriangle className="h-3.5 w-3.5" /> Free space is below the configured threshold.</p>}
          </>
        )}
        <dl className="grid grid-cols-[auto,1fr] gap-x-3 gap-y-0.5 pt-1 text-xs">
          <dt className="text-muted-foreground">Mode</dt>
          <dd><Pill>{d.storage_mode}</Pill></dd>
          <dt className="text-muted-foreground">Host path</dt>
          <dd className="break-all font-mono">{d.host_backup_root}</dd>
        </dl>
      </CardContent>
    </Card>
  );
}

function ActiveJobs({ d }: { d: Dashboard }) {
  const names = Object.fromEntries(d.sources.map((s) => [s.id, s.name]));
  return (
    <Card>
      <CardHeader><CardTitle>Active jobs</CardTitle></CardHeader>
      {d.active_jobs.length === 0 ? (
        <p className="p-3 text-xs text-muted-foreground">No jobs are running.</p>
      ) : (
        <ul className="divide-y">
          {d.active_jobs.map((j) => (
            <li key={j.id} className="space-y-1 px-3 py-2">
              <div className="flex items-center justify-between gap-2">
                <Link to={`/jobs/${j.id}`} className="min-w-0 truncate font-medium hover:underline">{names[j.source_id] ?? j.source_id} <span className="font-mono text-[11px] text-muted-foreground">{shortId(j.id)}</span></Link>
                <StatusBadge kind="job" value={j.state} />
              </div>
              <ProgressBar done={j.bytes_done} total={j.bytes_total} />
              <p className="text-[11px] text-muted-foreground">{j.kind.replace(/_/g, " ")} · {formatBytes(j.bytes_done)}{j.bytes_total ? ` of ${formatBytes(j.bytes_total)}` : ""} · {formatSpeed(j.speed_bps)}</p>
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function Failures({ d }: { d: Dashboard }) {
  const names = Object.fromEntries(d.sources.map((s) => [s.id, s.name]));
  return (
    <Card>
      <CardHeader><CardTitle>Recent failures (7 days)</CardTitle></CardHeader>
      {d.recent_failures.length === 0 ? (
        <p className="p-3 text-xs text-muted-foreground">No failed jobs in the last 7 days.</p>
      ) : (
        <ul className="divide-y">
          {d.recent_failures.map((j) => {
            const msg = j.error && typeof j.error.message === "string" ? j.error.message : null;
            return (
              <li key={j.id} className="flex items-start justify-between gap-2 px-3 py-2">
                <div className="min-w-0">
                  <Link to={`/jobs/${j.id}`} className="font-medium hover:underline">{names[j.source_id] ?? j.source_id} <span className="font-mono text-[11px] text-muted-foreground">{shortId(j.id)}</span></Link>
                  {msg && <p className="truncate text-xs text-muted-foreground" title={msg}>{msg}</p>}
                  <p className="text-[11px] text-muted-foreground"><Time value={j.finished_at ?? j.created_at} /> · {j.kind.replace(/_/g, " ")}</p>
                </div>
                <StatusBadge kind="job" value={j.state} />
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}

function Alerts({ d }: { d: Dashboard }) {
  if (d.alerts.length === 0) return null;
  return (
    <section aria-label="Alerts" className="space-y-1.5">
      {d.alerts.map((a) => (
        <div key={a.key} role="alert" className={`flex items-center gap-2 rounded-md border px-3 py-2 text-xs ${a.severity === "warning" ? "border-warning/40 bg-warning-soft text-warning" : "border-danger/40 bg-danger-soft text-danger"}`}>
          <AlertTriangle className="h-4 w-4 shrink-0" />
          <span className="font-medium">{a.title}</span>
          {a.since && <span className="text-foreground/70">since <Time value={a.since} /></span>}
        </div>
      ))}
    </section>
  );
}

function Loading() {
  return (
    <div className="space-y-3" aria-busy="true" aria-label="Loading overview">
      <div className="grid grid-cols-2 gap-2 lg:grid-cols-4">{[0, 1, 2, 3].map((i) => <Skeleton key={i} className="h-16" />)}</div>
      <Skeleton className="h-40" />
      <div className="grid gap-3 lg:grid-cols-2"><Skeleton className="h-40" /><Skeleton className="h-40" /></div>
    </div>
  );
}

export default function OverviewPage() {
  useDocumentTitle("Overview");
  const q = useDashboard();
  const { can } = useAuth();
  return (
    <>
      <PageHeader
        title="Overview"
        description="Is production protected and actually recoverable?"
        actions={<RunBackupButton sources={q.data?.sources.map((s) => ({ id: s.id, name: s.name, read_only_export: s.read_only_export })) ?? []} disabled={!q.data || !can("operator")} />}
      />
      <QueryState q={q} skeleton={<Loading />}>
        {(d) => (
          <div className="space-y-3">
            <Alerts d={d} />
            <Summary d={d} />
            <SourcesCard d={d} />
            <div className="grid gap-3 lg:grid-cols-2">
              <ActiveJobs d={d} />
              <StorageCard d={d} />
            </div>
            <Card>
              <CardHeader><CardTitle>Backup history · 120 days</CardTitle></CardHeader>
              <CardContent><Heatmap calendar={d.calendar} /></CardContent>
            </Card>
            <Failures d={d} />
          </div>
        )}
      </QueryState>
    </>
  );
}

import { AlertTriangle, HardDrive } from "lucide-react";
import { useSources, useStorage } from "@/api/queries";
import type { Storage } from "@/api/types";
import { PageHeader } from "@/components/page-header";
import { QueryState, DefaultSkeleton } from "@/components/query-state";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { ProgressBar } from "@/components/progress";
import { Pill, StatusBadge } from "@/components/status";
import { Time } from "@/components/time";
import { CopyButton } from "@/components/copy-button";
import { GrowthChart } from "@/features/storage/growth-chart";
import { RetentionCard } from "@/features/storage/retention";
import { StorageHealthCard } from "@/features/storage/StorageHealthCard";
import { formatBytes } from "@/lib/format";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Cloud } from "lucide-react";

function KV({ k, children }: { k: string; children: React.ReactNode }) {
  return (
    <>
      <dt className="text-muted-foreground">{k}</dt>
      <dd className="min-w-0">{children}</dd>
    </>
  );
}

function Problems({ s }: { s: Storage }) {
  const items = [...(s.mount_ok ? [] : [`Storage mount problem: ${s.mount_error ?? "unavailable or uninitialised"}`]), ...s.alerts];
  if (!items.length) return null;
  return (
    <section aria-label="Storage alerts" className="space-y-1.5">
      {items.map((a) => (
        <div key={a} role="alert" className="flex items-center gap-2 rounded-md border border-danger/40 bg-danger-soft px-3 py-2 text-xs text-danger">
          <AlertTriangle className="h-4 w-4 shrink-0" /> {a}
        </div>
      ))}
    </section>
  );
}

function Content({ s }: { s: Storage }) {
  const sources = useSources();
  const fs = s.filesystem;
  const dedup = s.deduplication;
  const names = Object.fromEntries((sources.data ?? []).map((x) => [x.id, x.name]));
  const physicalLabel = s.mode === "restic" ? "Repository size (physical)" : "Verified copies (physical)";
  const physical = s.mode === "restic" ? s.repository_bytes : s.verified_dir_bytes;
  return (
    <div className="space-y-3">
      <Problems s={s} />
      <div className="grid gap-3 lg:grid-cols-2">
        <Card>
          <CardHeader><CardTitle>Location</CardTitle><Pill>{s.mode}</Pill></CardHeader>
          <CardContent>
            <dl className="grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-xs">
              <KV k="Host path (BACKUP_ROOT)"><span className="break-all font-mono">{s.host_backup_root}</span> <CopyButton value={s.host_backup_root} label="Copy host path" /></KV>
              {Object.entries(s.container_paths).map(([k, v]) => (
                <KV key={k} k={`Container ${k}`}><span className="break-all font-mono">{v}</span></KV>
              ))}
              <KV k="Mount"><StatusBadge kind="health" value={s.mount_ok ? "ok" : "unreachable"} /></KV>
            </dl>
          </CardContent>
        </Card>
        <Card>
          <CardHeader><CardTitle>Capacity</CardTitle></CardHeader>
          <CardContent className="space-y-2">
            {fs ? (
              <>
                <div className="flex justify-between text-xs"><span>{formatBytes(fs.used)} used of {formatBytes(fs.total)}</span><span className="text-muted-foreground">{formatBytes(fs.free)} free</span></div>
                <ProgressBar done={fs.used} total={fs.total} label="Filesystem utilisation" />
              </>
            ) : (
              <p className="text-xs text-danger" role="alert">Filesystem capacity could not be read.</p>
            )}
            <dl className="grid grid-cols-[auto,1fr] gap-x-3 gap-y-1 text-xs">
              <KV k="Logical backup size">{formatBytes(s.logical_backup_bytes)}</KV>
              <KV k={physicalLabel}>{formatBytes(physical)}</KV>
              <KV k="Deduplication ratio">{dedup.ratio !== null ? `${dedup.ratio}×` : "not available"} <span className="text-[11px] text-muted-foreground">({dedup.note})</span></KV>
              <KV k="Quarantine">{formatBytes(s.quarantine_bytes)}{(s.quarantine_bytes ?? 0) > 0 && <span className="ml-1 text-warning">needs review</span>}</KV>
              <KV k="Staging">{formatBytes(s.staging_bytes)}</KV>
              <KV k="Recovery exports">{formatBytes(s.recovery_bytes)}</KV>
            </dl>
          </CardContent>
        </Card>
      </div>
      <Card>
        <CardHeader><CardTitle>Growth</CardTitle><span className="text-[11px] text-muted-foreground">Logical size of snapshots created per day</span></CardHeader>
        <CardContent><GrowthChart data={s.growth} /></CardContent>
      </Card>
      <StorageHealthCard />
      <RetentionCard sources={sources.data ?? []} />
      <Card>
        <CardHeader><CardTitle>Retention policy and maintenance</CardTitle></CardHeader>
        <Table>
          <TableHeader>
            <TableRow>
              <TableHead>Source</TableHead>
              <TableHead>Retention (d/w/m/y)</TableHead>
              <TableHead>Last repository check</TableHead>
              <TableHead>Depth</TableHead>
              <TableHead>Result</TableHead>
            </TableRow>
          </TableHeader>
          <TableBody>
            {Object.entries(s.retention).map(([id, r]) => {
              const m = s.maintenance[id];
              return (
                <TableRow key={id}>
                  <TableCell className="font-medium">{names[id] ?? id}</TableCell>
                  <TableCell>{r.daily} / {r.weekly} / {r.monthly} / {r.yearly}</TableCell>
                  <TableCell>{m?.last_check ? <Time value={m.last_check} /> : <span className="text-muted-foreground">never checked</span>}</TableCell>
                  <TableCell>{m?.last_check_level ?? "—"}</TableCell>
                  <TableCell>{m?.last_check_status ? <StatusBadge value={m.last_check_status} /> : <StatusBadge value="not_tested" />}</TableCell>
                </TableRow>
              );
            })}
            {Object.keys(s.retention).length === 0 && (
              <TableRow><TableCell colSpan={5} className="text-center text-muted-foreground">No sources configured.</TableCell></TableRow>
            )}
          </TableBody>
        </Table>
      </Card>
    </div>
  );
}

export default function StoragePage() {
  useDocumentTitle("Storage");
  const q = useStorage();
  return (
    <>
      <PageHeader title={<span className="flex items-center gap-2"><HardDrive className="h-5 w-5" />Storage</span>} description="Where backups live, how much space they use and what retention would remove." actions={<Button variant="outline" asChild><Link to="/storage/repositories"><Cloud /> Repositories</Link></Button>} />
      <QueryState q={q} skeleton={<DefaultSkeleton rows={6} />}>{(s) => <Content s={s} />}</QueryState>
    </>
  );
}

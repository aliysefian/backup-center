import { Link } from "react-router-dom";
import { AlertTriangle, Boxes, Plus } from "lucide-react";
import { useApplications } from "@/api/queries";
import type { AppOverviewItem } from "@/api/types";
import { useAuth } from "@/lib/auth";
import { PageHeader } from "@/components/page-header";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { EmptyState } from "@/components/empty-state";
import { QueryState } from "@/components/query-state";
import { Pill, StatusBadge } from "@/components/status";
import { Time } from "@/components/time";
import { ConsistencyChip, VerificationClassChip } from "@/features/applications/classes";
import { formatAge, formatBytes, formatDuration, humanize } from "@/lib/format";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";
import { cn } from "@/lib/utils";

const READINESS: Record<string, { tone: "success" | "warning" | "danger" | "neutral"; label: string }> = {
  ready: { tone: "success", label: "Ready to recover" },
  ready_with_gaps: { tone: "warning", label: "Recoverable with gaps" },
  not_ready: { tone: "danger", label: "Not ready" },
};

function Stat({ label, children, sub }: { label: string; children: React.ReactNode; sub?: React.ReactNode }) {
  return (
    <div className="min-w-0">
      <dt className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{label}</dt>
      <dd className="mt-0.5 font-medium">{children}</dd>
      {sub && <dd className="text-[11px] text-muted-foreground">{sub}</dd>}
    </div>
  );
}

/** Duration trend: real measured durations only; bars are scaled to the slowest run shown. */
export function DurationTrend({ items }: { items: AppOverviewItem["duration_trend"] }) {
  const max = Math.max(1, ...items.map((i) => i.duration_s ?? 0));
  if (items.length === 0) return <p className="text-xs text-muted-foreground">No runs yet.</p>;
  return (
    <ul className="flex h-12 items-end gap-1" aria-label="Backup duration trend">
      {items.map((i) => {
        const ok = i.state === "COMPLETED" || i.state === "COMPLETED_WITH_WARNINGS";
        return (
          <li key={i.job_id} className="flex h-full flex-1 items-end" title={`${i.at}: ${humanize(i.state)}${i.duration_s != null ? `, ${formatDuration(i.duration_s)}` : ""}${i.retries ? `, ${i.retries} retr${i.retries === 1 ? "y" : "ies"}` : ""}`}>
            <span className={cn("w-full rounded-sm", ok ? "bg-primary/70" : "bg-danger/70", i.retries > 0 && "ring-1 ring-warning")} style={{ height: `${Math.max(8, ((i.duration_s ?? 0) / max) * 100)}%` }} />
          </li>
        );
      })}
    </ul>
  );
}

export function AppCard({ a }: { a: AppOverviewItem }) {
  const ready = READINESS[a.restore_readiness];
  const retried = a.retry_frequency.runs ? Math.round((a.retry_frequency.with_retries / a.retry_frequency.runs) * 100) : 0;
  const offsiteBad = a.offsite.filter((o) => o.state !== "COMPLETED");
  return (
    <Card data-testid={`app-card-${a.source_id}`}>
      <CardHeader>
        <CardTitle className="flex flex-wrap items-center gap-2">
          {a.name}
          <Pill>{humanize(a.provider)} {a.application?.edition ? String(a.application.edition).toUpperCase() : ""} {a.application?.backup_version ?? a.application?.version ?? ""}</Pill>
          {!a.enabled && <Pill>disabled</Pill>}
        </CardTitle>
        <div className="flex flex-wrap items-center gap-1.5">
          <ConsistencyChip value={a.consistency_class} />
          <VerificationClassChip value={a.verification_class} />
          {ready && <Pill tone={ready.tone}>{ready.label}</Pill>}
          {a.active && <Link to={`/jobs/${a.active.job_id}`}><StatusBadge kind="job" value={a.active.state} /></Link>}
        </div>
      </CardHeader>
      <CardContent className="space-y-3">
        <dl className="grid gap-x-6 gap-y-3 text-xs sm:grid-cols-2 lg:grid-cols-4">
          <Stat label="Last native backup" sub={a.last_native_backup ? formatBytes(a.last_native_backup.size) : undefined}>
            {a.last_native_backup ? <Link className="text-primary hover:underline" to={`/snapshots/${a.last_native_backup.snapshot_id}`}><Time value={a.last_native_backup.at} /></Link> : "never"}
          </Stat>
          <Stat label="Recovery point age" sub={`RPO ${a.rpo_hours} h`}>
            <span className={cn(a.backup_age_seconds != null && !a.rpo_met && "text-danger")}>{a.backup_age_seconds != null ? formatAge(a.backup_age_seconds) : "—"}</span>
            {a.backup_age_seconds != null && <Pill tone={a.rpo_met ? "success" : "danger"} className="ml-1">{a.rpo_met ? "RPO met" : "RPO exceeded"}</Pill>}
          </Stat>
          <Stat label="Last verified backup" sub={a.last_verified_backup ? humanize(a.last_verified_backup.class) : "structure not verified yet"}>
            {a.last_verified_backup ? <Time value={a.last_verified_backup.at} /> : "never"}
          </Stat>
          <Stat label="Last restore verification" sub={a.last_restore_verification ? `${a.last_restore_verification.status}${a.last_restore_verification.duration_s ? ` in ${formatDuration(a.last_restore_verification.duration_s)}` : ""}` : "not performed: not proven restorable"}>
            {a.last_restore_verification ? <Time value={a.last_restore_verification.at} /> : "never"}
          </Stat>
          <Stat label="Local storage" sub={a.local_storage.ok ? `${formatBytes(a.local_storage.free)} free of ${formatBytes(a.local_storage.total)}` : a.local_storage.error}>
            <Pill tone={a.local_storage.ok ? "success" : "danger"}>{a.local_storage.ok ? "Healthy" : "Problem"}</Pill>
          </Stat>
          <Stat label="Offsite replication" sub={a.offsite.length === 0 ? "no repository assigned" : undefined}>
            {a.offsite.length === 0 ? <Pill tone="warning">none</Pill> : (
              <span className="flex flex-wrap gap-1">
                {a.offsite.map((o) => <Pill key={o.repository} tone={o.state === "COMPLETED" ? "success" : o.state.startsWith("FAILED") || o.state === "RETRY_WAIT" ? "danger" : "neutral"} >{o.repository}: {humanize(o.state)}</Pill>)}
              </span>
            )}
          </Stat>
          <Stat label="Retry frequency" sub={`${a.retry_frequency.with_retries} of ${a.retry_frequency.runs} recent runs`}>{retried}%</Stat>
          <Stat label="Next run"><Time value={a.next_run_at} /></Stat>
        </dl>
        {offsiteBad.some((o) => o.error) && <p className="text-xs text-danger">Offsite replication failed separately; the local backup is intact: {offsiteBad.find((o) => o.error)?.error}</p>}
        {a.missing_dependencies.length > 0 && (
          <div className="rounded-md border border-warning/40 bg-warning-soft p-2 text-xs" role="status">
            <p className="flex items-center gap-1 font-medium text-warning"><AlertTriangle className="h-3.5 w-3.5" /> Not covered by this backup</p>
            <ul className="mt-1 list-disc space-y-0.5 pl-4">
              {a.missing_dependencies.map((d) => <li key={d.id}><strong>{d.name}</strong> ({d.coverage}): {d.note}</li>)}
            </ul>
          </div>
        )}
        <div>
          <p className="mb-1 text-[11px] font-medium uppercase tracking-wide text-muted-foreground">Backup duration (last {a.duration_trend.length} runs; ring = needed a retry)</p>
          <DurationTrend items={a.duration_trend} />
        </div>
      </CardContent>
    </Card>
  );
}

export default function ApplicationsPage() {
  useDocumentTitle("Applications");
  const { can } = useAuth();
  const q = useApplications();
  return (
    <div>
      <PageHeader
        title="Applications"
        description="Application-aware backups. A completed transfer is not the same as a verified, recoverable application."
        actions={can("admin") ? <Button asChild><Link to="/sources/new/gitlab"><Plus /> Add GitLab backup</Link></Button> : undefined}
      />
      <QueryState q={q}>
        {(d) =>
          d.items.length === 0 ? (
            <Card>
              <EmptyState icon={Boxes} title="No application backups yet" description="Back up GitLab with its own native backup tool, without stopping it. The wizard discovers the installation on a registered server, checks the prerequisites and captures its configuration and secrets." action={can("admin") ? <Button asChild><Link to="/sources/new/gitlab"><Plus /> Add GitLab backup</Link></Button> : <p className="text-xs text-muted-foreground">Ask an administrator to add one.</p>} />
            </Card>
          ) : (
            <div className="space-y-3">{d.items.map((a) => <AppCard key={a.source_id} a={a} />)}</div>
          )
        }
      </QueryState>
    </div>
  );
}

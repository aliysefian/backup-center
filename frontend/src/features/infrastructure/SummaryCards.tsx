import type { InfraSummary } from "@/api/types";

function Tile({ label, value, sub, tone }: { label: string; value: React.ReactNode; sub?: React.ReactNode; tone?: "danger" | "warning" | "success" }) {
  const c = tone === "danger" ? "text-danger" : tone === "warning" ? "text-warning" : tone === "success" ? "text-success" : "";
  return (
    <div className="rounded-lg border bg-card px-3 py-2" data-testid={`tile-${label.toLowerCase().replace(/[^a-z]+/g, "-")}`}>
      <p className="text-[11px] font-medium uppercase tracking-wide text-muted-foreground">{label}</p>
      <p className={`mt-0.5 text-base font-semibold leading-6 ${c}`}>{value}</p>
      {sub && <p className="text-[11px] text-muted-foreground">{sub}</p>}
    </div>
  );
}

/** Intentionally excluded resources are shown separately and never counted as failures. */
export function SummaryCards({ d }: { d: InfraSummary }) {
  const t = d.totals as Record<string, number | string[] | null>;
  const n = (k: string) => Number(t[k] ?? 0);
  const failed = (t.failed_sources as string[]).length;
  return (
    <div className="grid grid-cols-2 gap-2 md:grid-cols-4 xl:grid-cols-5" aria-label="Infrastructure summary">
      <Tile label="Registered servers" value={n("registered_servers")} />
      <Tile label="Compose projects" value={n("compose_projects")} />
      <Tile label="PostgreSQL instances" value={n("postgres_instances")} />
      <Tile label="Databases" value={n("databases")} sub={n("excluded_databases") ? `${n("excluded_databases")} intentionally excluded` : undefined} />
      <Tile label="Database coverage" value={t.database_coverage_percent == null ? "—" : `${t.database_coverage_percent}%`} sub="protected ÷ (all − excluded)" tone={t.database_coverage_percent === 100 ? "success" : undefined} />
      <Tile label="Protected databases" value={n("protected_databases")} tone="success" />
      <Tile label="Unprotected databases" value={n("unprotected_databases")} tone={n("unprotected_databases") ? "danger" : undefined} />
      <Tile label="Partially protected projects" value={n("partially_protected_projects")} tone={n("partially_protected_projects") ? "warning" : undefined} />
      <Tile label="Failed backup sources" value={failed} tone={failed ? "danger" : undefined} sub={failed ? (t.failed_sources as string[]).join(", ") : undefined} />
      <Tile label="Stale backups" value={n("stale_backups")} tone={n("stale_backups") ? "warning" : undefined} sub="older than the RPO" />
      <Tile label="Restore verified" value={n("restore_verified_backups")} sub="latest backup proven restorable" />
    </div>
  );
}

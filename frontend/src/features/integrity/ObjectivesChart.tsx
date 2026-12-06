import type { ObjectivesHistory } from "@/api/types";
import { formatDuration } from "@/lib/format";

/** Observed RPO per day against the target, plus restore durations against the RTO. Unknown days are drawn hollow, never as a pass. */
export function ObjectivesChart({ h }: { h: ObjectivesHistory }) {
  const known = h.daily.filter((d) => d.worst_age_hours !== null);
  const missed = known.filter((d) => d.met === false).length;
  const ceiling = Math.max(h.rpo_hours * 2, ...known.map((d) => d.worst_age_hours ?? 0));
  return (
    <div data-testid="objectives-chart" className="space-y-2 text-xs">
      <p>
        RPO target <span className="font-medium">{h.rpo_hours}h</span>: {known.length === 0 ? "no backups in this period" : missed === 0 ? `met on all ${known.length} days with a backup` : <span className="font-medium text-danger">missed on {missed} of {known.length} days</span>}
      </p>
      <div className="relative flex h-16 items-end gap-px" role="img" aria-label={`Worst backup age per day over ${h.days} days`}>
        <div className="pointer-events-none absolute inset-x-0 border-t border-dashed border-muted-foreground" style={{ bottom: `${(h.rpo_hours / ceiling) * 100}%` }} title={`target ${h.rpo_hours}h`} />
        {h.daily.map((d) => (
          <div key={d.date} className="flex-1" title={`${d.date}: ${d.worst_age_hours === null ? "no data" : `worst age ${d.worst_age_hours}h`} · ${d.snapshots} backup(s)`}>
            <div
              className={d.worst_age_hours === null ? "w-full border border-dashed border-muted-foreground" : d.met ? "w-full bg-success" : "w-full bg-danger"}
              style={{ height: `${d.worst_age_hours === null ? 6 : Math.max(4, (d.worst_age_hours / ceiling) * 100)}%` }}
            />
          </div>
        ))}
      </div>
      <div>
        <p className="mb-1">Restore time{h.rto_minutes ? ` (target ${h.rto_minutes} min)` : " (no target set)"}</p>
        {h.restores.length === 0 ? <p className="text-muted-foreground">No restore test or drill in this period.</p> : (
          <ul className="divide-y rounded-md border">
            {h.restores.slice(-8).reverse().map((r, i) => (
              <li key={i} className="flex justify-between gap-2 px-2 py-1">
                <span>{r.kind === "recovery_drill" ? "Offsite drill" : "Restore test"} · {r.at ? new Date(r.at).toLocaleDateString() : "—"}</span>
                <span className={r.status !== "passed" || r.met === false ? "text-danger" : ""}>{r.status}{r.duration_seconds != null ? ` · ${formatDuration(r.duration_seconds)}` : ""}{r.met === false ? " · over target" : ""}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  );
}

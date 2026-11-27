import { toneVar, type Tone } from "@/components/status";
import { cn } from "@/lib/utils";

export interface Day {
  date: string;
  tone: Tone | "empty";
  label: string;
  counts: Record<string, number>;
}

const DANGER = new Set(["FAILED", "QUARANTINED"]);
const WARN = new Set(["COMPLETED_WITH_WARNINGS", "RETRYING", "INTERRUPTED"]);

/** Tone of a day = worst job state seen that day. No jobs -> "empty". */
export function dayTone(states: Record<string, number> | undefined): Tone | "empty" {
  const keys = Object.keys(states ?? {}).filter((k) => (states?.[k] ?? 0) > 0);
  if (keys.length === 0) return "empty";
  if (keys.some((k) => DANGER.has(k))) return "danger";
  if (keys.some((k) => WARN.has(k))) return "warning";
  if (keys.includes("COMPLETED")) return "success";
  if (keys.every((k) => k === "CANCELLED")) return "neutral";
  return "info";
}

function describe(counts: Record<string, number>): string {
  const parts = Object.entries(counts).filter(([, n]) => n > 0).map(([s, n]) => `${n} ${s.toLowerCase().replace(/_/g, " ")}`);
  return parts.length ? parts.join(", ") : "no backups";
}

export function buildDays(calendar: Record<string, Record<string, number>>, count = 120, today: Date = new Date()): Day[] {
  const days: Day[] = [];
  const base = Date.UTC(today.getUTCFullYear(), today.getUTCMonth(), today.getUTCDate());
  for (let i = count - 1; i >= 0; i--) {
    const date = new Date(base - i * 86400000).toISOString().slice(0, 10);
    const counts = calendar[date] ?? {};
    days.push({ date, tone: dayTone(counts), counts, label: `${date}: ${describe(counts)}` });
  }
  return days;
}

const LEGEND: { tone: Tone | "empty"; label: string }[] = [
  { tone: "empty", label: "No backup" },
  { tone: "success", label: "Completed" },
  { tone: "warning", label: "Warnings / retry" },
  { tone: "danger", label: "Failed" },
];

export function Heatmap({ calendar, today }: { calendar: Record<string, Record<string, number>>; today?: Date }) {
  const days = buildDays(calendar, 120, today);
  const lead = new Date(days[0].date + "T00:00:00Z").getUTCDay(); // pad so rows are weekdays
  return (
    <div>
      <div className="overflow-x-auto pb-1">
        <div role="list" aria-label="Backup history, last 120 days" className="grid w-max grid-flow-col grid-rows-7 gap-[3px]">
          {Array.from({ length: lead }).map((_, i) => (
            <div key={`pad${i}`} aria-hidden className="h-3 w-3" />
          ))}
          {days.map((d) => (
            <div
              key={d.date}
              role="listitem"
              tabIndex={-1}
              aria-label={d.label}
              title={d.label}
              data-tone={d.tone}
              data-date={d.date}
              className={cn("h-3 w-3 rounded-[2px]", d.tone === "empty" && "border border-dashed border-border bg-transparent")}
              style={d.tone === "empty" ? undefined : { backgroundColor: toneVar[d.tone] }}
            />
          ))}
        </div>
      </div>
      <ul className="mt-2 flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-muted-foreground" aria-label="Legend">
        {LEGEND.map((l) => (
          <li key={l.label} className="flex items-center gap-1">
            <span
              aria-hidden
              className={cn("h-2.5 w-2.5 rounded-[2px]", l.tone === "empty" && "border border-dashed border-border")}
              style={l.tone === "empty" ? undefined : { backgroundColor: toneVar[l.tone] }}
            />
            {l.label}
          </li>
        ))}
      </ul>
    </div>
  );
}

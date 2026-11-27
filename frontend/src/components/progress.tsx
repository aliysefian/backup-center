import { cn } from "@/lib/utils";
import { percent } from "@/lib/format";

/**
 * Progress bar. Determinate ONLY when `total` is known (> 0). Otherwise it is indeterminate while `active`
 * (no aria-valuenow, animated) and renders an empty track when not active.
 */
export function ProgressBar({ done, total, active = true, className, label }: { done: number; total: number | null | undefined; active?: boolean; className?: string; label?: string }) {
  const pct = percent(done, total);
  if (pct === null) {
    return (
      <div role="progressbar" aria-label={label ?? "Progress (total unknown)"} aria-busy={active} data-indeterminate="true" className={cn("relative h-1.5 w-full overflow-hidden rounded-full bg-muted", className)}>
        {active && <div className="absolute inset-y-0 left-0 w-1/3 animate-indeterminate rounded-full bg-primary/70" />}
      </div>
    );
  }
  return (
    <div role="progressbar" aria-label={label ?? "Progress"} aria-valuemin={0} aria-valuemax={100} aria-valuenow={Math.round(pct)} data-indeterminate="false" className={cn("h-1.5 w-full overflow-hidden rounded-full bg-muted", className)}>
      <div className="h-full rounded-full bg-primary transition-[width] duration-300" style={{ width: `${pct}%` }} />
    </div>
  );
}

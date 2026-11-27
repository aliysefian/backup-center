import { formatDateTime, formatRelative, parseDate } from "@/lib/format";

/** Relative time with the absolute time (browser locale, optional zone) as tooltip. */
export function Time({ value, tz, relative = true }: { value: string | null | undefined; tz?: string; relative?: boolean }) {
  const d = parseDate(value);
  if (!d) return <span className="text-muted-foreground">—</span>;
  const abs = formatDateTime(value, tz) + (tz ? ` (${tz})` : "");
  return (
    <time dateTime={d.toISOString()} title={abs} className="whitespace-nowrap">
      {relative ? formatRelative(value) : formatDateTime(value, tz)}
    </time>
  );
}

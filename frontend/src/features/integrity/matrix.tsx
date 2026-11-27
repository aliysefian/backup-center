import type { MatrixRow, VerificationRecord } from "@/api/types";
import { StatusBadge } from "@/components/status";
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { Time } from "@/components/time";
import { humanize } from "@/lib/format";

export const COLUMNS: { key: keyof Pick<MatrixRow, "transfer" | "sha256" | "archive" | "restore" | "application">; label: string }[] = [
  { key: "transfer", label: "Transfer" },
  { key: "sha256", label: "SHA-256" },
  { key: "archive", label: "Archive" },
  { key: "restore", label: "Restore" },
  { key: "application", label: "Application" },
];

export function IntegrityMatrix({ rows }: { rows: MatrixRow[] }) {
  return (
    <Table aria-label="Resource verification matrix">
      <TableHeader>
        <TableRow>
          <TableHead>Resource</TableHead>
          {COLUMNS.map((c) => (
            <TableHead key={c.key}>{c.label}</TableHead>
          ))}
        </TableRow>
      </TableHeader>
      <TableBody>
        {rows.map((r) => (
          <TableRow key={`${r.kind}:${r.name}`}>
            <TableCell>
              <span className="font-medium">{r.name}</span>
              <span className="ml-1.5 text-[11px] text-muted-foreground">{r.kind}{r.required ? "" : " · optional"}</span>
            </TableCell>
            {COLUMNS.map((c) => (
              <TableCell key={c.key}>
                <StatusBadge kind="verify" value={r[c.key]} />
              </TableCell>
            ))}
          </TableRow>
        ))}
      </TableBody>
    </Table>
  );
}

/** Exactly what depth a check ran at. Never implies "full" unless the backend said full. */
export function levelLabel(kind: string, level: string | null | undefined): string {
  if (kind === "repository_check") {
    switch (level) {
      case "metadata":
        return "Metadata only: repository structure checked, data not read";
      case "sampled":
        return "Sampled: only a subset of data was read";
      case "full":
        return "Full: all data was read";
      default:
        return "Level not recorded";
    }
  }
  return level ? humanize(level) : "—";
}

function subsetOf(d: Record<string, unknown> | null): string | null {
  if (!d) return null;
  const v = d.subset ?? d.sampled ?? d.read_data_subset;
  return typeof v === "string" || typeof v === "number" ? String(v) : null;
}

export function VerificationHistory({ items }: { items: VerificationRecord[] }) {
  return (
    <Table aria-label="Verification history">
      <TableHeader>
        <TableRow>
          <TableHead>Check</TableHead>
          <TableHead>Depth</TableHead>
          <TableHead>Result</TableHead>
          <TableHead>Started</TableHead>
        </TableRow>
      </TableHeader>
      <TableBody>
        {items.map((v) => {
          const subset = v.kind === "repository_check" && v.level === "sampled" ? subsetOf(v.details) : null;
          return (
            <TableRow key={v.id}>
              <TableCell>{humanize(v.kind)}</TableCell>
              <TableCell>
                <span data-testid="level-label">{levelLabel(v.kind, v.level)}</span>
                {subset && <span className="ml-1 text-[11px] text-muted-foreground">({subset})</span>}
              </TableCell>
              <TableCell><StatusBadge kind="verify" value={v.status} /></TableCell>
              <TableCell><Time value={v.started_at} /></TableCell>
            </TableRow>
          );
        })}
      </TableBody>
    </Table>
  );
}

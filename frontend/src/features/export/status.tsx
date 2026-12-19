import { AlertTriangle, CheckCircle2, CircleHelp, Clock, Download, ShieldAlert, WifiOff, XCircle } from "lucide-react";
import type { ExportCatalogRow, ExportConnection, ExportCoverageRow, ExportEvaluation, ExportGeneration, ExportImporting } from "@/api/types";
import { Chip } from "@/components/status";

type D = Parameters<typeof Chip>[0]["d"];

/** What the PRODUCTION server did (from its own exports/report). An unreachable server is "Unknown", never "Failed". */
export const GENERATION: Record<ExportGeneration, D> = {
  ok: { tone: "success", label: "Exports on schedule", icon: CheckCircle2 },
  overdue: { tone: "danger", label: "No new export", icon: Clock },
  failed_reported: { tone: "danger", label: "Server reports a failure", icon: XCircle },
  unknown: { tone: "neutral", label: "Production state unknown", icon: CircleHelp, dashed: true },
};
/** What BACKUP CENTER did with what was published. */
export const IMPORTING: Record<ExportImporting, D> = {
  ok: { tone: "info", label: "Importing", icon: Download },
  idle: { tone: "success", label: "Up to date", icon: CheckCircle2 },
  lagging: { tone: "warning", label: "Import lagging", icon: AlertTriangle },
  failing: { tone: "danger", label: "Import failing", icon: XCircle },
};
export const CONNECTION: Record<ExportConnection, D> = {
  ok: { tone: "success", label: "SFTP reachable", icon: CheckCircle2 },
  failing: { tone: "warning", label: "SFTP unreachable", icon: WifiOff },
  hostkey_mismatch: { tone: "danger", label: "Host key mismatch", icon: ShieldAlert },
  never: { tone: "neutral", label: "Not connected yet", icon: CircleHelp, dashed: true },
};
export const COVERAGE: Record<ExportCoverageRow["status"], D> = {
  confirmed: { tone: "success", label: "Confirmed (imported, fresh)", icon: CheckCircle2 },
  stale: { tone: "danger", label: "Stale", icon: Clock },
  failing: { tone: "danger", label: "Server reports a failure", icon: XCircle },
  unknown: { tone: "neutral", label: "Unknown", icon: CircleHelp, dashed: true },
  not_imported_yet: { tone: "warning", label: "Configured, not imported yet", icon: Download },
  configured_not_imported: { tone: "warning", label: "Reported by the server, no import source", icon: AlertTriangle },
};
export const CATALOG: Record<ExportCatalogRow["state"], D> = {
  discovered: { tone: "info", label: "Waiting for import", icon: Download },
  importing: { tone: "info", label: "Importing", icon: Download },
  imported: { tone: "success", label: "Imported", icon: CheckCircle2 },
  failed: { tone: "danger", label: "Failed", icon: XCircle },
  expired: { tone: "danger", label: "Expired on the server", icon: Clock },
  rejected: { tone: "danger", label: "Rejected (invalid manifest)", icon: ShieldAlert },
  skipped: { tone: "neutral", label: "Skipped (latest only)", icon: CircleHelp, dashed: true },
};

export function EvaluationChips({ ev }: { ev: ExportEvaluation }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-1" data-testid="export-chips">
      <Chip d={CONNECTION[ev.connection]} />
      <Chip d={GENERATION[ev.generation]} title="What the production server published, judged only while Backup Center could look" />
      <Chip d={IMPORTING[ev.importing]} title="What Backup Center did with the published exports" />
    </span>
  );
}

/** A reported state is a statement of the server at the time of its last status document, not live health. */
export function reportedAge(seconds: number | null): string {
  if (seconds == null) return "never";
  if (seconds < 90) return "just now";
  const m = Math.round(seconds / 60);
  if (m < 90) return `${m} min ago`;
  const h = Math.round(m / 60);
  return h < 48 ? `${h} h ago` : `${Math.round(h / 24)} d ago`;
}

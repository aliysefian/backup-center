import { describe, expect, it, vi } from "vitest";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import type { ExportEvaluation, ExportMigration, ExportSourceDetail } from "@/api/types";
import { RunBackupButton } from "@/components/run-backup";
import { EvaluationChips, reportedAge } from "./status";
import { StandardSshWarning } from "./StandardSshWarning";
import { configErrors, emptyConfigDraft, splitDatabases, toRequest } from "./configDraft";

const wrap = (ui: React.ReactElement) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter>{ui}</MemoryRouter>
  </QueryClientProvider>
);
const ev = (o: Partial<ExportEvaluation> = {}): ExportEvaluation => ({ generation: "ok", importing: "idle", connection: "ok", last_export_at: null, last_imported_export_at: null, pending: 0, failed: 0, expected_interval_hours: 6, reported_last_success: null, reported_failure: null, status_age_seconds: 60, ...o });

describe("status chips keep production, connection and import apart", () => {
  it("an unreachable server is unknown, never 'failed'", () => {
    render(<EvaluationChips ev={ev({ generation: "unknown", connection: "failing" })} />);
    const chips = screen.getByTestId("export-chips");
    expect(within(chips).getByText("SFTP unreachable")).toBeInTheDocument();
    expect(within(chips).getByText("Production state unknown")).toBeInTheDocument();
    expect(within(chips).queryByText(/failure|failed/i)).toBeNull();
  });
  it("an overdue server, a reported failure and an import backlog are three different statements", () => {
    const { rerender } = render(<EvaluationChips ev={ev({ generation: "overdue" })} />);
    expect(screen.getByText("No new export")).toBeInTheDocument();
    rerender(<EvaluationChips ev={ev({ generation: "failed_reported" })} />);
    expect(screen.getByText("Server reports a failure")).toBeInTheDocument();
    rerender(<EvaluationChips ev={ev({ importing: "lagging", pending: 3 })} />);
    expect(screen.getByText("Import lagging")).toBeInTheDocument();
    expect(screen.getByText("Exports on schedule")).toBeInTheDocument();
  });
  it("a host key mismatch is shown as a security problem", () => {
    render(<EvaluationChips ev={ev({ connection: "hostkey_mismatch" })} />);
    expect(screen.getByText("Host key mismatch")).toBeInTheDocument();
  });
  it("describes how old a reported status is", () => {
    expect(reportedAge(null)).toBe("never");
    expect(reportedAge(30)).toBe("just now");
    expect(reportedAge(10 * 60)).toBe("10 min ago");
    expect(reportedAge(5 * 3600)).toBe("5 h ago");
    expect(reportedAge(5 * 86400)).toBe("5 d ago");
  });
});

describe("no action ever suggests running a backup on a read-only export server", () => {
  it("the Run Backup button lists only sources the central server backs up itself", () => {
    render(wrap(<RunBackupButton sources={[{ id: "a", name: "Classic", enabled: true }, { id: "b", name: "Export", enabled: true, read_only_export: true }]} />));
    expect(screen.getByRole("button", { name: /run backup/i })).toBeEnabled();
    expect(screen.queryByText("Export")).toBeNull();
  });
  it("with only export sources the button is disabled", () => {
    render(wrap(<RunBackupButton sources={[{ id: "b", name: "Export", enabled: true, read_only_export: true }]} />));
    expect(screen.getByRole("button", { name: /run backup/i })).toBeDisabled();
  });
  it("the standard SSH warning points at the safer mode", () => {
    render(wrap(<StandardSshWarning />));
    expect(screen.getByText(/unrestricted command channel/i)).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Read-only Backup Export/i })).toHaveAttribute("href", "/export");
  });
});

describe("proposed configuration draft", () => {
  it("requires explicit databases and refuses unsafe file sources", () => {
    const d = emptyConfigDraft();
    expect(configErrors(d)).toContain("Add at least one source");
    d.postgresql.push({ id: "sport-db", project: "sport", service: "postgres", username: "backup_user", databases: "", credential_ref: "" });
    expect(configErrors(d).join(" ")).toMatch(/list the databases explicitly/);
    d.postgresql[0].databases = "sport, analytics";
    expect(configErrors(d)).toEqual([]);
    for (const path of ["/etc/shadow", "/root/.ssh", "/opt/../etc", "relative", "/var", "/var/run/docker.sock"]) {
      d.files = [{ id: "x", path }];
      expect(configErrors(d).join(" "), path).toMatch(/not an allowed source/);
    }
    d.files = [{ id: "media", path: "/opt/sport/media" }];
    expect(configErrors(d)).toEqual([]);
    d.files = [{ id: "sport-db", path: "/opt/sport/media" }];
    expect(configErrors(d)).toContain("Source ids must be unique");
  });
  it("sends only reviewed values: explicit databases, no automatic inclusion, no credentials", () => {
    const d = emptyConfigDraft();
    d.postgresql.push({ id: "sport-db", project: "sport", service: "postgres", username: "", databases: "a,\n b", credential_ref: "sport-backup" });
    const body = toRequest(d);
    expect(body.postgresql[0]).toMatchObject({ databases: ["a", "b"], globals_backup: true, credential_ref: "sport-backup", username: "backup_user" });
    expect(JSON.stringify(body)).not.toMatch(/password|auto_include/i);
    expect(splitDatabases("x, ,y\nz")).toEqual(["x", "y", "z"]);
  });
});

// the pages read their data through the query hooks: replace them with fixed data
const detail: ExportSourceDetail = {
  source_id: "prod1-sport-db", name: "prod1: sport-db", enabled: true, export_source_id: "sport-db", provider: "postgresql_logical", evaluation: ev({ pending: 1 }), latest_export: null, last_snapshot: null, last_job: null,
  catalog: [
    { id: "c1", export_id: "20261219T010000Z-aaaaaaaa", state: "failed", completed_at: "2026-12-19T01:00:00Z", size_bytes: 1000, artifacts: 3, snapshot_id: null, imported_at: null, attempts: 2, error_code: "export_changed", error: "the published export changed", job_id: null },
    { id: "c2", export_id: "20261219T020000Z-bbbbbbbb", state: "rejected", completed_at: "2026-12-19T02:00:00Z", size_bytes: 0, artifacts: 0, snapshot_id: null, imported_at: null, attempts: 0, error_code: "manifest_invalid", error: "sha256 malformed", job_id: null },
    { id: "c3", export_id: "20261219T030000Z-cccccccc", state: "imported", completed_at: "2026-12-19T03:00:00Z", size_bytes: 5000, artifacts: 3, snapshot_id: "s1", imported_at: "2026-12-19T03:05:00Z", attempts: 1, error_code: null, error: null, job_id: "j1" },
  ],
  transfer_history: [], snapshots: [], producer_report: { id: "sport-db", last_status: "failed", last_success: null, last_failure_category: "pg_auth_failed" }, producer_schedule: { id: "sport-db", on_calendar: "*-*-* 00/6:00:00", expected_interval_hours: 6 },
  note: "'Import' downloads the next completed export. Backup Center never asks the production server to create a backup.",
};
vi.mock("@/api/queries", async (orig) => {
  const m = await orig<typeof import("@/api/queries")>();
  return { ...m, useExportSource: () => ({ data: detail, isLoading: false, isError: false, isSuccess: true, error: null, refetch: vi.fn() }) };
});
vi.mock("@/lib/auth", () => ({ useAuth: () => ({ can: () => true, user: { username: "admin", role: "admin" } }) }));

describe("export source page", () => {
  it("offers to import, retry and discover, and never to run a backup on the production server", async () => {
    const { default: ExportSourcePage } = await import("@/pages/ExportSourcePage");
    const { MemoryRouter: R, Route, Routes } = await import("react-router-dom");
    render(
      <QueryClientProvider client={new QueryClient()}>
        <R initialEntries={["/export/sources/prod1-sport-db"]}><Routes><Route path="/export/sources/:sourceId" element={<ExportSourcePage />} /></Routes></R>
      </QueryClientProvider>,
    );
    expect(await screen.findByRole("button", { name: /Import available exports/i })).toBeEnabled();
    expect(screen.getByRole("button", { name: /Discover exports/i })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /run (production )?backup/i })).toBeNull();
    const rows = screen.getAllByTestId("export-row");
    expect(rows).toHaveLength(3);
    expect(within(rows[0]).getByRole("button", { name: /Retry download/i })).toBeInTheDocument(); // failed: retryable
    expect(within(rows[1]).queryByRole("button", { name: /Retry/i })).toBeNull(); // rejected manifests are never trusted again
    expect(within(rows[1]).getByText(/Rejected/)).toBeInTheDocument();
    expect(within(rows[2]).getByRole("link", { name: "open" })).toHaveAttribute("href", "/snapshots/s1");
    expect(screen.getByText(/Server reports its last backup failed: pg_auth_failed/)).toBeInTheDocument();
    expect(screen.getByText(/never asks the production server to create a backup/i)).toBeInTheDocument();
  });
});

describe("migration checklist", () => {
  const mig: ExportMigration = {
    steps: [
      { key: "first_export_imported", label: "A first export was generated locally and imported", done: true, verified_by: "Backup Center catalog" },
      { key: "legacy_credentials_revoked", label: "The old unrestricted SSH access was revoked ON THE PRODUCTION SERVER", done: false, verified_by: "administrator statement (Backup Center cannot revoke it and does not claim to)" },
    ],
    legacy_sources: [{ source_id: "legacy-db", name: "legacy", enabled: true, schedule_enabled: true, health: "ok", health_checked_at: null }],
    security_complete: false, note: "The migration is not security-complete while the old unrestricted SSH credentials remain valid.",
  };
  it("is not security-complete while the old access may exist, and says who vouches for each step", async () => {
    const { MigrationCard } = await import("@/pages/ExportServerPage");
    const onAck = vi.fn();
    render(wrap(<MigrationCard serverId="prod1" state={mig} canAdmin onAck={onAck} />));
    expect(screen.getByText("not security-complete")).toBeInTheDocument();
    expect(screen.getByTestId("migration-step-first_export_imported")).toHaveTextContent("✓");
    expect(screen.getByTestId("migration-step-legacy_credentials_revoked")).toHaveTextContent("○");
    expect(screen.getByText(/Backup Center cannot revoke it and does not claim to/)).toBeInTheDocument();
    expect(screen.getByText("still scheduled")).toBeInTheDocument();
    const confirm = within(screen.getByTestId("migration-step-legacy_credentials_revoked")).getByRole("button", { name: "Confirm" });
    confirm.click();
    expect(onAck).toHaveBeenCalledWith({ legacy_credentials_revoked: true });
    expect(within(screen.getByTestId("migration-step-first_export_imported")).queryByRole("button")).toBeNull(); // computed steps cannot be ticked by hand
  });
  it("viewers cannot confirm anything", async () => {
    const { MigrationCard } = await import("@/pages/ExportServerPage");
    render(wrap(<MigrationCard serverId="prod1" state={mig} canAdmin={false} onAck={vi.fn()} />));
    expect(screen.queryByRole("button", { name: "Confirm" })).toBeNull();
  });
});

describe("disabling the old way from the migration card", () => {
  it("offers to disable a still-scheduled standard-SSH source, and to enable it again", async () => {
    const { MigrationCard } = await import("@/pages/ExportServerPage");
    const onLegacy = vi.fn();
    const state: ExportMigration = { steps: [], security_complete: false, note: "n", legacy_sources: [{ source_id: "legacy-db", name: "legacy", enabled: true, schedule_enabled: true, health: "ok", health_checked_at: null }, { source_id: "old2", name: "old2", enabled: false, schedule_enabled: false, health: "ok", health_checked_at: null }] };
    render(wrap(<MigrationCard serverId="prod1" state={state} canAdmin onAck={vi.fn()} onLegacy={onLegacy} />));
    screen.getByRole("button", { name: "Disable the old way" }).click();
    expect(onLegacy).toHaveBeenCalledWith("legacy-db", true);
    screen.getByRole("button", { name: "Enable again" }).click();
    expect(onLegacy).toHaveBeenCalledWith("old2", false);
  });
  it("viewers see no buttons", async () => {
    const { MigrationCard } = await import("@/pages/ExportServerPage");
    const state: ExportMigration = { steps: [], security_complete: false, note: "n", legacy_sources: [{ source_id: "a", name: "a", enabled: true, schedule_enabled: true, health: "ok", health_checked_at: null }] };
    render(wrap(<MigrationCard serverId="prod1" state={state} canAdmin={false} onAck={vi.fn()} onLegacy={vi.fn()} />));
    expect(screen.queryByRole("button")).toBeNull();
  });
});

describe("offsite (S3) assignment of an import source", () => {
  it("adds and removes only this source, keeping every other assignment", async () => {
    const { withAssignment } = await import("./OffsiteCard");
    const cur = { other: ["*"], mine: ["gitlab-backup.tar"], empty: [] as string[] };
    expect(withAssignment(cur, "mine", true)).toEqual({ other: ["*"], mine: ["*"] });
    expect(withAssignment(cur, "mine", false)).toEqual({ other: ["*"] });
    expect(withAssignment({}, "new", true)).toEqual({ new: ["*"] });
  });
});

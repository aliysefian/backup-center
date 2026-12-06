import { expect, test } from "@playwright/test";
import { mockApi, sourceFixture, jobFixture, OPERATOR } from "./helpers";

const storage = {
  mode: "restic", host_backup_root: "/srv/backups", container_paths: { verified: "/backups/verified", repositories: "/backups/repositories" },
  mount_ok: true, mount_error: null, filesystem: { total: 1_000_000_000_000, free: 700_000_000_000, used: 300_000_000_000 },
  logical_backup_bytes: 50_000_000_000, repository_bytes: 20_000_000_000, verified_dir_bytes: 1000, quarantine_bytes: 0, staging_bytes: 0, recovery_bytes: 0,
  deduplication: { ratio: 2.5, logical_bytes: 50_000_000_000, physical_bytes: 20_000_000_000, note: "ratio of logical backup size to bytes physically stored" },
  growth: [{ date: "2026-11-25", logical_bytes: 1_000_000_000 }, { date: "2026-11-26", logical_bytes: 2_000_000_000 }],
  retention: { "prod-01": { daily: 14, weekly: 8, monthly: 12, yearly: 2 } },
  maintenance: { "prod-01": { last_check: null, last_check_level: null, last_check_status: null } },
  alerts: [], marker: "m",
};
const preview = {
  source_id: "prod-01", policy: { daily: 14, weekly: 8, monthly: 12, yearly: 2 }, blocked: false, blocked_reason: null,
  keep: [{ id: "keepsnap-1", created_at: "2026-11-26T00:00:00Z", reasons: ["daily"] }],
  remove: [{ id: "oldsnap-01", created_at: "2026-01-01T00:00:00Z", logical_size: 1_000_000 }],
  reclaim_logical_bytes: 1_000_000, reclaim_physical_estimate_bytes: null, note: "Exact reclaimed space is only known after pruning.",
};
const health = {
  ok: false,
  locations: [{ name: "verified", path: "/backups/verified", exists: true, marker: false, mount_point: "/backups", free: 700_000_000_000, total: 1_000_000_000_000 }],
  warnings: [{ severity: "error", code: "no_marker", message: "verified: marker .backup-center-marker missing in /backups/verified (the mount may be absent or uninitialised)" },
    { severity: "warning", code: "single_host", message: "No enabled offsite repository: all backup data is on this one host." }],
};
const base = { "GET /storage/health": health, "GET /storage": storage, "GET /sources": [sourceFixture()], "GET /storage/retention/preview": preview };

test("storage shows paths, dedup, maintenance as never checked", async ({ page }) => {
  await mockApi(page, base);
  await page.goto("/storage");
  await expect(page.getByText("/srv/backups").first()).toBeVisible();
  await expect(page.getByText("2.5×")).toBeVisible();
  await expect(page.getByText("never checked")).toBeVisible();
  await expect(page.getByText("Would remove (1)")).toBeVisible();
  await expect(page.getByText("Dry run only")).toBeVisible();
});

test("admin applies retention only after confirmation", async ({ page }) => {
  const recorded = await mockApi(page, { ...base, "POST /storage/retention/apply": () => ({ status: 202, body: { jobs: ["ret00001"], skipped_busy: [] } }), "GET /jobs/:id": { ...jobFixture({ id: "ret00001" }), config_revision: 1, params: {}, stage_durations: {}, result: null, report_path: null, available_at: "", resources: [], transitions: [], elapsed_seconds: null, eta_seconds: null } });
  await page.goto("/storage");
  await page.getByRole("button", { name: /Apply retention/ }).click();
  expect(recorded.some((r) => r.path === "/storage/retention/apply")).toBe(false);
  await page.getByRole("button", { name: /Delete 1 snapshot/ }).click();
  await expect(page).toHaveURL(/\/jobs\/ret00001/);
  expect(recorded.find((r) => r.path === "/storage/retention/apply")?.body).toEqual({ source_id: "prod-01", prune: true, confirm: true });
});

test("operator cannot apply retention; mount problems are surfaced", async ({ page }) => {
  await mockApi(page, { ...base, "GET /storage": { ...storage, mount_ok: false, mount_error: "marker missing", alerts: ["free space below threshold"] } }, { user: OPERATOR });
  await page.goto("/storage");
  await expect(page.getByText("Storage mount problem: marker missing")).toBeVisible();
  await expect(page.getByText("free space below threshold")).toBeVisible();
  await expect(page.getByRole("button", { name: /Apply retention/ })).toHaveCount(0);
});

test("storage health shows a missing mount marker and the single-host warning", async ({ page }) => {
  await mockApi(page, base);
  await page.goto("/storage");
  const card = page.getByTestId("storage-health");
  await expect(card.getByText("problem found")).toBeVisible();
  await expect(card.getByText(/marker .backup-center-marker missing/)).toBeVisible();
  await expect(card.getByText(/all backup data is on this one host/)).toBeVisible();
});

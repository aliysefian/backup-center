import { expect, test } from "@playwright/test";
import { apiError, jobFixture, jobDetailFixture, mockApi, mockSse, sse } from "./helpers";

const dashboard = (over: Record<string, unknown> = {}) => ({
  sources: [
    { id: "prod-01", name: "Production 01", protection: "unproven", last_verified_at: "2026-11-27T00:12:00Z", last_verified_age_seconds: 3600, last_snapshot_id: "snap1", restore_test_status: "not_tested", next_run_at: "2026-11-28T03:00:00Z", health: "ok", failing: false, last_failure: null, resources: { databases: 1, directories: 2 }, objectives: { rpo_hours: 30, rpo_met: true, rto_minutes: null, observed_rto_seconds: null, rto_met: null }, last_drill: null },
  ],
  active_jobs: [], recent_failures: [jobFixture({ id: "failjob-0000-0000", state: "FAILED", error: { message: "disk full" } })],
  storage: { total: 1_000_000_000_000, free: 600_000_000_000, used: 400_000_000_000, ok: true }, storage_mode: "restic", host_backup_root: "/srv/backups",
  calendar: { "2026-11-26": { COMPLETED: 1 }, "2026-11-25": { FAILED: 1 } }, alerts: [], heartbeats: { worker_age_seconds: 5, scheduler_age_seconds: 5 }, ...over,
});

test("overview shows unproven protection (never green) and one primary action", async ({ page }) => {
  await mockApi(page, { "GET /dashboard": dashboard() });
  await page.goto("/");
  await expect(page.getByRole("heading", { name: "Overview" })).toBeVisible();
  const badge = page.locator('[data-status="unproven"] [data-tone]');
  await expect(badge).toHaveAttribute("data-tone", "warning");
  await expect(page.locator('[data-status="not_tested"] [data-tone]').first()).toHaveAttribute("data-tone", "neutral");
  await expect(page.getByRole("button", { name: /Run Backup/ })).toHaveCount(1);
  await expect(page.getByText("/srv/backups")).toBeVisible();
  await expect(page.getByRole("list", { name: /Backup history/ })).toBeVisible();
  await expect(page.getByRole("link", { name: /failjob-/ })).toBeVisible();
});

test("run backup navigates to the live job", async ({ page }) => {
  const id = "newjob01-0000-0000";
  const recorded = await mockApi(page, {
    "GET /dashboard": dashboard(),
    "POST /sources/:id/run": () => ({ status: 202, body: jobFixture({ id, state: "QUEUED" }) }),
    "GET /jobs/:id": jobDetailFixture({ id, state: "QUEUED" }),
  });
  await mockSse(page, id, sse([{ id: 1, event: "end", data: { state: "QUEUED" } }]));
  await page.goto("/");
  await page.getByRole("button", { name: /Run Backup/ }).click();
  await expect(page).toHaveURL(new RegExp(`/jobs/${id}`));
  const post = recorded.find((r) => r.method === "POST" && r.path === "/sources/prod-01/run");
  expect(post?.headers["x-csrf-token"]).toBe("csrf-token-abc");
});

test("overview error state is actionable", async ({ page }) => {
  await mockApi(page, { "GET /dashboard": apiError(500, "internal_error", "internal server error", "cid-9999") });
  await page.goto("/");
  await expect(page.getByRole("alert")).toContainText("internal server error");
  await expect(page.getByRole("alert")).toContainText("cid-9999");
});

test("overview empty state without sources", async ({ page }) => {
  await mockApi(page, { "GET /dashboard": dashboard({ sources: [], recent_failures: [] }) });
  await page.goto("/");
  await expect(page.getByText("No sources yet")).toBeVisible();
  await expect(page.getByRole("button", { name: /Run Backup/ })).toBeDisabled();
});

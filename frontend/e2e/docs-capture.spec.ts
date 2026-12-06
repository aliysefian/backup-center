import { expect, test } from "@playwright/test";
import { dashboardFixture, jobDetailFixture, mockApi, mockSse, page as paged, snapshotFixture, sourceFixture, sse } from "./helpers";

test.skip(!process.env.CAPTURE_DOCS, "Run explicitly with CAPTURE_DOCS=1 to regenerate the site screenshots");

const source = sourceFixture({ last_verified_at: "2026-12-01T02:18:00Z", next_run_at: "2026-12-03T03:00:00Z" });
const snapshot = snapshotFixture({ created_at: "2026-12-01T02:18:00Z" });
const job = jobDetailFixture({
  state: "COMPLETED", started_at: "2026-12-01T02:06:00Z", finished_at: "2026-12-01T02:18:00Z",
  snapshot_id: snapshot.id, stage_durations: { PREFLIGHT: 2, DATABASE_BACKUP: 120, FILE_TRANSFER: 400, VERIFY: 70, RESTORE_TEST: 100 },
});

const integrity = {
  legend: ["passed", "failed", "pending", "not_tested", "not_applicable", "warning"],
  sources: [{
    source_id: source.id, source_name: source.name, job_id: job.id, snapshot_id: snapshot.id, checked_at: snapshot.created_at,
    matrix: [
      { kind: "database", name: "appdb", required: true, transfer: "passed", sha256: "passed", archive: "passed", restore: "passed", application: "passed", details: {} },
      { kind: "directory", name: "media", required: true, transfer: "passed", sha256: "passed", archive: "not_applicable", restore: "not_applicable", application: "not_tested", details: {} },
    ],
    verifications: [],
  }],
};

const routes = {
  "GET /dashboard": dashboardFixture({
    sources: [{ id: source.id, name: source.name, protection: "protected", last_verified_at: snapshot.created_at, last_verified_age_seconds: 3600,
      last_snapshot_id: snapshot.id, restore_test_status: "passed", next_run_at: "2026-12-02T03:00:00Z", health: "ok", failing: false,
      last_failure: null, resources: { databases: 1, directories: 1 }, objectives: { rpo_hours: 30, rpo_met: true, rto_minutes: null, observed_rto_seconds: null, rto_met: null }, last_drill: null }],
    recent_failures: [],
  }),
  "GET /sources": [source],
  "GET /jobs/:id": job,
  "GET /integrity": integrity,
  "GET /snapshots": paged([snapshot]),
  "GET /recovery": paged([]),
  "GET /snapshots/:id/files": { prefix: "", items: [{ name: "databases", type: "dir", size: 100, files: 1 }, { name: "media", type: "dir", size: 900, files: 5 }], total: 2, page: 1, page_size: 200 },
};

const screens = [
  { id: "overview", path: "/", heading: "Overview" },
  { id: "sources", path: "/sources", heading: "Sources" },
  { id: "configure", path: "/sources/new", heading: "Add source" },
  { id: "jobs", path: `/jobs/${job.id}`, heading: /Backup · prod-01/i },
  { id: "integrity", path: "/integrity", heading: "Integrity Center" },
  { id: "recovery", path: "/recovery", heading: "Recovery Center" },
];

for (const viewport of [{ name: "desktop", width: 1280, height: 800 }, { name: "mobile", width: 390, height: 844 }]) {
  test(`capture documentation tour ${viewport.name}`, async ({ page }) => {
    await page.setViewportSize({ width: viewport.width, height: viewport.height });
    await mockApi(page, routes);
    await mockSse(page, job.id, sse([
      { id: 1, event: "log", data: { id: 1, ts: "2026-12-01T02:06:00Z", level: "INFO", message: "SSH connection and host key verified" } },
      { id: 2, event: "log", data: { id: 2, ts: "2026-12-01T02:16:00Z", level: "INFO", message: "Checksums and archive structure passed" } },
      { id: 3, event: "log", data: { id: 3, ts: "2026-12-01T02:18:00Z", level: "INFO", message: "Snapshot published after restore test" } },
      { id: 4, event: "end", data: { state: "COMPLETED" } },
    ]));
    for (const screen of screens) {
      await page.goto(screen.path);
      await expect(page.getByRole("heading", { name: screen.heading }).first()).toBeVisible();
      if (screen.id === "jobs") await expect(page.getByText("Snapshot published after restore test")).toBeVisible();
      if (screen.id === "integrity" && viewport.name === "mobile") {
        await page.evaluate(() => window.scrollTo(0, 535));
      }
      await page.screenshot({ path: `../site/public/tour/${screen.id}-${viewport.name}.png`, animations: "disabled" });
    }
  });
}

import { expect, test } from "@playwright/test";
import { OPERATOR, VIEWER, apiError, jobFixture, mockApi, page as pg, resp, snapshotFixture, sourceFixture } from "./helpers";

const SNAP = "snap0001-aaaa-bbbb-cccc-000000000001";
const SNAP2 = "snap0002-aaaa-bbbb-cccc-000000000002";

const routes = (extra: Record<string, unknown> = {}) => ({
  "GET /sources": [sourceFixture()],
  "GET /snapshots": pg([snapshotFixture(), snapshotFixture({ id: SNAP2, created_at: "2026-11-26T00:12:00Z" })]),
  "GET /snapshots/:id": ({ params }: { params: Record<string, string> }) => snapshotFixture({ id: params.id }),
  "GET /snapshots/:id/files": ({ url }: { url: URL }) =>
    url.searchParams.get("prefix") === "media"
      ? { prefix: "media", items: [{ name: "cover.jpg", type: "file", size: 2048, sha256: "a".repeat(64), path: "media/cover.jpg" }], total: 1, page: 1, page_size: 200 }
      : { prefix: "", items: [{ name: "media", type: "dir", size: 4096, files: 2 }, { name: "readme.txt", type: "file", size: 12, sha256: "b".repeat(64), path: "readme.txt" }], total: 2, page: 1, page_size: 200 },
  "GET /snapshots/:id/manifest": { manifest: { version: 1, files: "2 files (see /files)" }, signature_valid: true },
  ...extra,
});

test("snapshot list groups by source and opens detail", async ({ page }) => {
  await mockApi(page, routes());
  await page.goto("/snapshots");
  await expect(page.getByTestId("snapshot-row")).toHaveCount(2);
  await expect(page.getByText("Production 01").first()).toBeVisible();
  // restore test not run => grey, never success
  await expect(page.getByTestId("snapshot-row").first().locator('[data-tone="success"]')).toHaveCount(2); // sha256 + archive passed only
  await expect(page.getByTestId("snapshot-row").first().getByText("Restore test: Not tested")).toHaveAttribute("data-tone", "neutral");
  await page.getByTestId("snapshot-row").first().getByRole("link").first().click();
  await expect(page).toHaveURL(new RegExp(`/snapshots/${SNAP}`));
});

test("file browser, breadcrumbs, manifest signature and download for admin", async ({ page }) => {
  await mockApi(page, routes());
  await page.goto(`/snapshots/${SNAP}?tab=files`);
  await page.getByRole("button", { name: /^media/ }).click();
  await expect(page.getByText("cover.jpg")).toBeVisible();
  const dl = page.getByRole("link", { name: "Download cover.jpg" });
  await expect(dl).toHaveAttribute("href", `/api/v1/snapshots/${SNAP}/download?path=media%2Fcover.jpg`);
  await page.getByRole("button", { name: "root" }).click();
  await expect(page.getByText("readme.txt")).toBeVisible();
  await page.getByRole("tab", { name: "Manifest" }).click();
  await expect(page.getByTestId("signature-state")).toHaveAttribute("data-valid", "true");
});

test("invalid manifest signature is shown as a failure and missing manifest handled", async ({ page }) => {
  await mockApi(page, routes({ "GET /snapshots/:id/manifest": { manifest: {}, signature_valid: false } }));
  await page.goto(`/snapshots/${SNAP}?tab=manifest`);
  await expect(page.getByTestId("signature-state")).toHaveAttribute("data-valid", "false");
  await mockApi(page, routes({ "GET /snapshots/:id/report": () => apiError(410, "error", "manifest missing on storage") }));
  await page.goto(`/snapshots/${SNAP}?tab=report`);
  await expect(page.getByText("Report is not available")).toBeVisible();
});

test("operator can start verification and lands on the job page; no download link", async ({ page }) => {
  const rec = await mockApi(page, routes({
    "POST /snapshots/:id/verify": () => resp(202, jobFixture({ id: "job-verify-1", kind: "verify", state: "QUEUED", finished_at: null })),
    "GET /jobs/:id": () => ({ ...jobFixture({ id: "job-verify-1", state: "QUEUED", finished_at: null }), config_revision: 1, params: {}, stage_durations: {}, result: null, report_path: null, available_at: "", resources: [], transitions: [], elapsed_seconds: null, eta_seconds: null }),
  }), { user: OPERATOR });
  await page.route("**/api/v1/jobs/job-verify-1/events**", (r) => r.fulfill({ status: 200, headers: { "Content-Type": "text/event-stream" }, body: "event: end\ndata: {}\n\n" }));
  await page.goto(`/snapshots/${SNAP}?tab=files`);
  await expect(page.getByRole("link", { name: /^Download/ })).toHaveCount(0);
  await expect(page.getByRole("button", { name: "Export" })).toHaveCount(0);
  await page.goto(`/snapshots/${SNAP}`);
  await page.getByRole("button", { name: "Restore test" }).click();
  await expect(page).toHaveURL(/jobs\/job-verify-1/);
  expect(rec.find((r) => r.path.endsWith("/verify"))?.body).toEqual({ restore_test: true });
});

test("viewer sees no mutating actions", async ({ page }) => {
  await mockApi(page, routes(), { user: VIEWER });
  await page.goto(`/snapshots/${SNAP}`);
  await expect(page.getByRole("button", { name: "Verify SHA-256" })).toHaveCount(0);
  await expect(page.getByRole("button", { name: /Pin/ })).toHaveCount(0);
});

test("summary shows observed vs expected, the previous snapshot and the completeness flag", async ({ page }) => {
  await mockApi(page, routes({
    "GET /snapshots/:id/inventory": {
      snapshot_id: SNAP, storage_mode: "restic", file_count: 3, logical_size: 300, indexed_files: 3, previous_snapshot_id: SNAP2,
      resources: [{ name: "media", files: 3, bytes: 300, previous: { files: 10, bytes: 1000 }, expected: { min_files: 10, max_shrink_percent: 20, action: "warn" } }],
      expectations: { status: "suspect", findings: [{ resource: "media", code: "below_min_files", message: "media: 3 files, expected at least 10", suspect: true }] },
      storage_note: "Content is stored deduplicated and encrypted in the restic repository under repositories/.",
    },
  }));
  await page.goto(`/snapshots/${SNAP}`);
  const media = page.getByTestId("resource-media");
  await expect(media.getByText("observed 3 files")).toBeVisible();
  await expect(media.getByText(/previous snapshot 10 files/)).toBeVisible();
  await expect(media.getByText(/\(-70% files\)/)).toBeVisible();
  await expect(media.getByText(/at least 10 files; no more than 20% smaller than before/)).toBeVisible();
  await expect(page.getByRole("alert").filter({ hasText: "Completeness checks flagged this snapshot" })).toBeVisible();
  await expect(page.getByText("media: 3 files, expected at least 10")).toBeVisible();
});

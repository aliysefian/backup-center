import { expect, test } from "@playwright/test";
import { jobFixture, mockApi, page as pg, resp, snapshotFixture, sourceFixture } from "./helpers";

const routes = (extra: Parameters<typeof mockApi>[1] = {}) => ({
  "GET /sources": [sourceFixture()],
  "GET /snapshots": pg([snapshotFixture()]),
  "GET /recovery": pg([]),
  "GET /snapshots/:id/files": { prefix: "", items: [{ name: "databases", type: "dir", size: 100, files: 2 }, { name: "media", type: "dir", size: 900, files: 5 }], total: 2, page: 1, page_size: 200 },
  "POST /recovery/validate": { ok: true, issues: [], files: 7, bytes: 1000, free_bytes: 5e10, destination: "/srv/backups/recovery/<request-id>/" },
  ...extra,
});

async function walkToValidate(p: import("@playwright/test").Page) {
  await p.getByRole("radio", { name: /production 01/i }).check();
  await p.getByRole("button", { name: "Next" }).click();
  await p.getByRole("radio").first().check();
  await p.getByRole("button", { name: "Next" }).click();
}

test("recovery wizard: export selected resources and land on the job", async ({ page }) => {
  const rec = await mockApi(page, routes({ "POST /recovery": resp(202, jobFixture({ id: "rec-job-1", kind: "export", state: "QUEUED" })) }));
  await page.goto("/recovery");
  await walkToValidate(page);
  await page.getByRole("radio", { name: /selected databases/i }).check();
  await page.getByRole("checkbox", { name: "Select media" }).check();
  await page.getByRole("button", { name: "Next" }).click();
  await expect(page.getByRole("radio", { name: /direct production restore/i })).toBeDisabled();
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: /validate selection/i }).click();
  await expect(page.getByText("Selection is valid")).toBeVisible();
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: /execute export/i }).click();
  await expect(page.getByTestId("recovery-result")).toBeVisible();
  await expect(page.getByRole("link", { name: /open job/i })).toHaveAttribute("href", "/jobs/rec-job-1");
  const post = rec.find((r) => r.method === "POST" && r.path === "/recovery");
  expect(post?.body).toMatchObject({ mode: "export", resources: ["media"] });
  expect(post?.headers["x-csrf-token"]).toBeTruthy();
});

test("recovery wizard: failed validation blocks execution and shows issues", async ({ page }) => {
  await mockApi(page, routes({ "POST /recovery/validate": { ok: false, issues: ["insufficient free space in the recovery directory"], files: 7, bytes: 1000, free_bytes: 10, destination: "x" } }));
  await page.goto("/recovery");
  await walkToValidate(page);
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("button", { name: /validate selection/i }).click();
  await expect(page.getByText(/insufficient free space/)).toBeVisible();
  await expect(page.getByRole("button", { name: "Next" })).toBeDisabled();
});

test("restore test shows the loadability disclaimer", async ({ page }) => {
  await mockApi(page, routes());
  await page.goto("/recovery");
  await walkToValidate(page);
  await page.getByRole("button", { name: "Next" }).click();
  await page.getByRole("radio", { name: /^restore test/i }).check();
  await expect(page.getByTestId("restore-test-disclaimer")).toContainText("not validate production roles");
});

test("past recovery requests are listed", async ({ page }) => {
  await mockApi(page, routes({
    "GET /recovery": pg([{ id: "r1", snapshot_id: "snap0001-aaaa", source_id: "prod-01", resources: [], mode: "export", destination: null, status: "completed", requested_by: "admin", created_at: "2026-11-26T10:00:00Z", finished_at: null, job_id: "job-77777777", report: null }]),
  }));
  await page.goto("/recovery");
  await expect(page.getByRole("link", { name: "job-7777" })).toHaveAttribute("href", "/jobs/job-77777777");
});

test("recovery list error state is actionable", async ({ page }) => {
  await mockApi(page, routes({ "GET /recovery": resp(500, { error: { code: "internal_error", message: "boom", correlation_id: "cid-rec-1", details: null } }) }));
  await page.goto("/recovery");
  await expect(page.getByText("cid-rec-1")).toBeVisible();
});

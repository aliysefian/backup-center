import { expect, test } from "@playwright/test";
import { jobFixture, mockApi, OPERATOR, VIEWER } from "./helpers";

const integrity = {
  legend: ["passed", "failed", "pending", "not_tested", "not_applicable", "warning"],
  sources: [
    {
      source_id: "prod-01", source_name: "Production 01", job_id: "j1", snapshot_id: "snap0001-aaaa", checked_at: "2026-11-27T00:12:00Z",
      matrix: [
        { kind: "database", name: "appdb", required: true, transfer: "passed", sha256: "passed", archive: "passed", restore: "not_tested", application: "pending", details: {} },
        { kind: "directory", name: "media", required: true, transfer: "passed", sha256: "failed", archive: "not_applicable", restore: "not_applicable", application: "not_applicable", details: {} },
      ],
      verifications: [{ id: 1, kind: "repository_check", level: "sampled", status: "passed", snapshot_id: null, started_at: "2026-11-26T01:00:00Z", finished_at: null, details: { subset: "10%" } }],
    },
  ],
};

test("matrix, legend and exact repository check level", async ({ page }) => {
  await mockApi(page, { "GET /integrity": integrity });
  await page.goto("/integrity");
  await expect(page.getByRole("heading", { name: "Integrity Center" })).toBeVisible();
  const row = page.getByRole("row", { name: /appdb/ });
  await expect(row.locator('[data-status="not_tested"] [data-tone]')).toHaveAttribute("data-tone", "neutral");
  await expect(row.locator('[data-status="pending"] [data-tone]')).toHaveAttribute("data-tone", "neutral");
  await expect(page.getByRole("row", { name: /media/ }).locator('[data-status="failed"] [data-tone]')).toHaveAttribute("data-tone", "danger");
  await expect(page.getByTestId("level-label")).toContainText("Sampled");
  await expect(page.getByTestId("level-label")).not.toContainText("Full");
  await expect(page.getByRole("list", { name: "Status legend" })).toBeVisible();
});

test("repository check posts chosen level and opens the job", async ({ page }) => {
  const recorded = await mockApi(page, {
    "GET /integrity": integrity,
    "POST /integrity/repository-check": () => ({ status: 202, body: jobFixture({ id: "repo0001", kind: "repository_check", state: "QUEUED" }) }),
    "GET /jobs/:id": () => ({ status: 404, body: { error: { code: "not_found", message: "x", correlation_id: "c", details: null } } }),
  });
  await page.goto("/integrity");
  await page.getByRole("button", { name: "Repository check" }).click();
  await expect(page).toHaveURL(/\/jobs\/repo0001/);
  const post = recorded.find((r) => r.path === "/integrity/repository-check");
  expect(post?.body).toEqual({ source_id: "prod-01", level: "metadata" });
});

test("viewer cannot start checks", async ({ page }) => {
  await mockApi(page, { "GET /integrity": integrity }, { user: VIEWER });
  await page.goto("/integrity");
  await expect(page.getByRole("button", { name: "Repository check" })).toBeDisabled();
  await expect(page.getByRole("button", { name: "Restore test" })).toBeDisabled();
});

test("operator can restore-test the latest snapshot", async ({ page }) => {
  const recorded = await mockApi(page, {
    "GET /integrity": integrity,
    "POST /snapshots/:id/verify": () => ({ status: 202, body: jobFixture({ id: "ver00001", kind: "restore_test", state: "QUEUED" }) }),
  }, { user: OPERATOR });
  await page.goto("/integrity");
  await page.getByRole("button", { name: "Restore test" }).click();
  await expect(page).toHaveURL(/\/jobs\/ver00001/);
  expect(recorded.find((r) => r.path === "/snapshots/snap0001-aaaa/verify")?.body).toEqual({ restore_test: true });
});

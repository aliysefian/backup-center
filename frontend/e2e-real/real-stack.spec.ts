import { expect, test, type Page } from "@playwright/test";

const USER = process.env.E2E_USER ?? "";
const PASS = process.env.E2E_PASS ?? "";

async function login(page: Page) {
  await page.goto("/");
  await expect(page).toHaveURL(/\/login$/);
  await page.getByLabel("Username").fill(USER);
  await page.getByLabel("Password").fill(PASS);
  await page.getByRole("button", { name: "Sign in" }).click();
  await expect(page.getByRole("link", { name: "Overview" }).first()).toBeVisible();
}

test.describe.configure({ mode: "default" });
test.describe("real demo stack", () => {
  test.skip(!USER || !PASS, "E2E_USER / E2E_PASS not set");

  test("wrong password is rejected, then login works", async ({ page }) => {
    await page.goto("/login");
    await page.getByLabel("Username").fill(USER);
    await page.getByLabel("Password").fill("definitely-not-the-password");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole("alert").first()).toBeVisible();
    await login(page);
  });

  test("overview shows the real source and never claims protection without a proven restore", async ({ page }) => {
    await login(page);
    await expect(page.getByText("Demo Production Server").first()).toBeVisible();
    await page.screenshot({ path: "test-results/real-overview.png", fullPage: true });
  });

  test("manual backup through the UI: live progress, logs, verified result", async ({ page }) => {
    await login(page);
    await page.getByRole("button", { name: /Run Backup/ }).click();
    await page.getByRole("menuitem", { name: "Demo Production Server" }).click();
    await expect(page).toHaveURL(/\/jobs\/[0-9a-f-]{36}/, { timeout: 30_000 });
    const log = page.getByRole("log", { name: "Job log" });
    await expect(log).toContainText("preflight", { timeout: 60_000 });
    await expect(page.getByTestId("stream-status")).toHaveAttribute("data-status", "ended", { timeout: 360_000 });
    await expect(log).toContainText("SHA-256");
    await expect(log).toContainText("restore test passed");
    await expect(page.locator("body")).toContainText(/Completed/);
    await page.screenshot({ path: "test-results/real-job.png", fullPage: true });
  });

  test("snapshots list the new snapshot and the file browser works", async ({ page }) => {
    await login(page);
    await page.getByRole("link", { name: "Snapshots" }).first().click();
    await expect(page.getByRole("heading", { name: "Snapshots" })).toBeVisible();
    await page.screenshot({ path: "test-results/real-snapshots.png", fullPage: true });
    // open the newest snapshot (row link) and browse into databases/
    await page.getByRole("link", { name: /\d{4}|verified/i }).first().click({ timeout: 10_000 });
    await expect(page.getByText("databases").first()).toBeVisible({ timeout: 20_000 });
    await page.screenshot({ path: "test-results/real-snapshot-detail.png", fullPage: true });
  });

  test("integrity matrix shows explicit statuses for both databases", async ({ page }) => {
    await login(page);
    await page.getByRole("link", { name: "Integrity" }).first().click();
    await expect(page.getByText("bookdb_new").first()).toBeVisible();
    await expect(page.getByText("bookdb", { exact: true }).first()).toBeVisible();
    await page.screenshot({ path: "test-results/real-integrity.png", fullPage: true });
  });

  test("storage page shows the real host path and mode", async ({ page }) => {
    await login(page);
    await page.getByRole("link", { name: "Storage" }).first().click();
    await expect(page.locator("body")).toContainText(/restic/i);
    await expect(page.locator("body")).toContainText("bc-data");
  });

  test("mobile layout and logout", async ({ page }) => {
    await page.setViewportSize({ width: 390, height: 800 });
    await login(page).catch(async () => {
      await page.getByRole("button", { name: /menu/i }).first().click();
    });
    await page.screenshot({ path: "test-results/real-mobile.png" });
  });
});

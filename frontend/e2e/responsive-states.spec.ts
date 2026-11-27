import { expect, test, type Page } from "@playwright/test";
import { apiError, dashboardFixture, emptyRoutes, jobFixture, mockApi, page as paged, snapshotFixture, sourceFixture } from "./helpers";

const SIZES = [
  { name: "mobile", width: 390, height: 844 },
  { name: "tablet", width: 768, height: 1024 },
  { name: "desktop", width: 1280, height: 800 },
];
const PAGES = ["/", "/sources", "/jobs", "/snapshots", "/integrity", "/recovery", "/storage", "/activity", "/settings"];

function populated() {
  return {
    ...emptyRoutes(),
    "GET /dashboard": dashboardFixture(),
    "GET /sources": [sourceFixture()],
    "GET /jobs": paged([jobFixture(), jobFixture({ id: "job99999-aaaa", state: "FAILED", integrity_status: "not_tested", restore_status: "not_tested" })]),
    "GET /snapshots": paged([snapshotFixture()]),
  };
}

async function noHorizontalOverflow(page: Page) {
  const over = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
  expect(over, "page must not scroll horizontally").toBeLessThanOrEqual(1);
}

for (const s of SIZES) {
  test.describe(`responsive layout @ ${s.width}px`, () => {
    test.use({ viewport: { width: s.width, height: s.height } });

    for (const path of PAGES) {
      test(`${path} has no horizontal overflow`, async ({ page }) => {
        await mockApi(page, populated());
        await page.goto(path);
        await expect(page.locator("main h1").first()).toBeVisible();
        await page.waitForLoadState("networkidle");
        await noHorizontalOverflow(page);
      });
    }

    test("navigation adapts", async ({ page }) => {
      await mockApi(page, populated());
      await page.goto("/");
      const nav = page.getByRole("navigation", { name: "Main" });
      if (s.width >= 1024) {
        await expect(nav).toBeVisible();
        await expect(page.getByRole("button", { name: "Open navigation" })).toBeHidden();
      } else {
        await expect(nav).toBeHidden();
        await page.getByRole("button", { name: "Open navigation" }).click();
        await expect(page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Backup Jobs" })).toBeVisible();
        await page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Backup Jobs" }).click();
        await expect(page).toHaveURL(/\/jobs$/);
      }
    });
  });
}

test.describe("empty and error states", () => {
  test("empty jobs, snapshots and sources show meaningful empty states", async ({ page }) => {
    await mockApi(page, emptyRoutes());
    for (const p of ["/jobs", "/snapshots", "/sources"]) {
      await page.goto(p);
      await expect(page.getByTestId("empty-state").first()).toBeVisible();
    }
  });

  test("API failure shows message, correlation id and a working retry", async ({ page }) => {
    let fail = true;
    await mockApi(page, { ...emptyRoutes(), "GET /jobs": () => (fail ? apiError(500, "internal_error", "internal server error", "cid-fail-42") : paged([jobFixture()])) });
    await page.goto("/jobs");
    const alert = page.getByRole("alert").first();
    await expect(alert).toContainText("internal server error");
    await expect(alert).toContainText("cid-fail-42");
    fail = false;
    await alert.getByRole("button", { name: "Retry" }).click();
    await expect(page.getByRole("alert")).toHaveCount(0);
  });

  test("theme toggle persists across reload", async ({ page }) => {
    await mockApi(page, emptyRoutes());
    await page.emulateMedia({ colorScheme: "light" });
    await page.goto("/");
    await page.setViewportSize({ width: 1280, height: 800 });
    await expect(page.locator("html")).not.toHaveClass(/dark/);
    await page.getByRole("button", { name: "Switch to dark theme" }).click();
    await expect(page.locator("html")).toHaveClass(/dark/);
    await page.reload();
    await expect(page.locator("html")).toHaveClass(/dark/);
  });

  test("respects prefers-color-scheme when nothing is stored", async ({ page }) => {
    await mockApi(page, emptyRoutes());
    await page.emulateMedia({ colorScheme: "dark" });
    await page.goto("/");
    await expect(page.locator("html")).toHaveClass(/dark/);
  });
});

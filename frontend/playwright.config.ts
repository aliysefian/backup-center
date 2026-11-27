import { defineConfig, devices } from "@playwright/test";

/**
 * BASE_URL selects the target:
 *  - unset: serves ./dist (run `npm run build` first) with e2e/serve-dist.mjs (mocked specs use page.route, no backend needed)
 *  - http://localhost:8080: run against the real demo stack (see README, "E2E against the demo stack")
 */
const baseURL = process.env.BASE_URL ?? "http://127.0.0.1:4173";

export default defineConfig({
  testDir: "./e2e",
  timeout: 30_000,
  expect: { timeout: 7_000 },
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: process.env.CI ? 1 : 0,
  reporter: [["list"], ["html", { open: "never" }]],
  use: { baseURL, trace: "retain-on-failure", screenshot: "only-on-failure", locale: "en-US", timezoneId: "UTC" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
  webServer: process.env.BASE_URL
    ? undefined
    : { command: "node e2e/serve-dist.mjs", url: "http://127.0.0.1:4173", reuseExistingServer: true, timeout: 180_000 },
});

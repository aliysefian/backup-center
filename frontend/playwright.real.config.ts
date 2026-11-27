import { defineConfig, devices } from "@playwright/test";

/** Specs in e2e-real/ run against the REAL demo stack (no API mocks).
 *  E2E_BASE_URL (default http://localhost:8080), E2E_USER / E2E_PASS must be set (see README). */
export default defineConfig({
  testDir: "./e2e-real",
  timeout: 420_000,
  expect: { timeout: 15_000 },
  workers: 1,
  fullyParallel: false,
  reporter: [["list"]],
  use: { baseURL: process.env.E2E_BASE_URL ?? "http://localhost:8080", trace: "retain-on-failure", screenshot: "on", locale: "en-US", timezoneId: "UTC" },
  projects: [{ name: "chromium", use: { ...devices["Desktop Chrome"] } }],
});

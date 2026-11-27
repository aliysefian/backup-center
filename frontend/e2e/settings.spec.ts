import { expect, test } from "@playwright/test";
import { ADMIN, VIEWER, mockApi, resp } from "./helpers";

const settings = {
  application: { timezone: "Asia/Tehran", default_schedule: "03:00", demo_mode: false },
  defaults: { retention: { daily: 14, weekly: 8, monthly: 12, yearly: 2 }, verification: { database_restore_test: true }, custom_key: "keep-me" },
  runtime: { max_parallel_jobs: 1, retry_attempts: 3, restore_test_enabled: true, freshness_hours: 30 },
  infrastructure: [{ key: "BACKUP_ROOT", value: "/srv/backups", requires_restart: true, note: "Host bind-mount path." }],
  security: { session_hours: 12, cookie_secure: false, login_max_attempts: 5, allow_production_restore: false },
};
const policy = {
  events: { backup_failed: true, backup_success: false },
  dedup_window_minutes: 360,
  providers: {
    email: { enabled: false, host: "", port: 587, starttls: true, username: "", password_file: "/x/secret", from: "", to: [] },
    telegram: { enabled: false, bot_token_file: "", chat_id: "" },
    webhook: { enabled: false, url: "", secret_file: "" },
  },
  events_catalog: { backup_failed: "error", backup_success: "info" },
};

test("application tab warns that infrastructure keys need a restart", async ({ page }) => {
  await mockApi(page, { "GET /settings": settings });
  await page.goto("/settings");
  await expect(page.getByRole("note")).toContainText("cannot be changed from the UI");
  await expect(page.getByText("BACKUP_ROOT", { exact: true }).last()).toBeVisible();
  await expect(page.getByText("/srv/backups")).toBeVisible();
});

test("defaults save preserves unknown keys", async ({ page }) => {
  const rec = await mockApi(page, { "GET /settings": settings, "PUT /settings": { ok: true } });
  await page.goto("/settings?tab=defaults");
  await page.getByLabel("Daily").fill("20");
  await page.getByRole("button", { name: "Save defaults" }).click();
  await expect.poll(() => rec.find((r) => r.method === "PUT" && r.path === "/settings")).toBeTruthy();
  const body = rec.find((r) => r.method === "PUT")!.body as { defaults: Record<string, unknown> };
  expect(body.defaults.custom_key).toBe("keep-me");
  expect(body.defaults.retention).toMatchObject({ daily: 20, weekly: 8 });
});

test("notifications: stored secret is never shown and only typed secrets are sent", async ({ page }) => {
  const rec = await mockApi(page, { "GET /notifications": { policy, alerts: [] }, "PUT /notifications": { ok: true } });
  await page.goto("/settings?tab=notifications");
  await expect(page.getByLabel("Password")).toHaveValue("");
  await expect(page.locator("body")).not.toContainText("/x/secret");
  await page.getByRole("button", { name: "Save notifications" }).click();
  await expect.poll(() => rec.some((r) => r.method === "PUT")).toBe(true);
  expect((rec.find((r) => r.method === "PUT")!.body as Record<string, unknown>).secrets).toBeUndefined();
});

test("notification test reports not-dispatched honestly", async ({ page }) => {
  await mockApi(page, { "GET /notifications": { policy, alerts: [] }, "POST /notifications/test": { dispatched: false } });
  await page.goto("/settings?tab=notifications");
  await page.getByRole("button", { name: /send test notification/i }).click();
  await expect(page.getByText(/Nothing was dispatched/)).toBeVisible();
});

test("users: password length validated and self row is locked", async ({ page }) => {
  await mockApi(page, {
    "GET /users": [ADMIN, { ...ADMIN, id: "u9", username: "bob", role: "viewer" }],
    "POST /users": resp(201, { ...ADMIN, id: "u10", username: "alice", role: "viewer" }),
  });
  await page.goto("/settings?tab=users");
  await expect(page.getByLabel("Active: admin")).toBeDisabled();
  await page.getByRole("button", { name: "New user" }).click();
  await page.getByLabel("Username").fill("alice");
  await page.getByLabel("Initial password").fill("short");
  await page.getByRole("button", { name: "Create user" }).click();
  await expect(page.getByText("Use at least 12 characters")).toBeVisible();
});

test("viewer sees read-only tabs only", async ({ page }) => {
  await mockApi(page, { "GET /settings": settings, "GET /schedules": [] }, { user: VIEWER });
  await page.goto("/settings");
  await expect(page.getByRole("tab", { name: "Users" })).toHaveCount(0);
  await expect(page.getByRole("tab", { name: "Notifications" })).toHaveCount(0);
  await expect(page.getByRole("tab", { name: "Security" })).toBeVisible();
});

test("activity (admin) lists audit entries with filter", async ({ page }) => {
  const rec = await mockApi(page, {
    "GET /audit": { items: [{ id: 1, ts: "2026-11-27T08:00:00Z", actor: "admin", action: "source.create", target: "prod-01", ip: "10.0.0.1", detail: { revision: 1 }, correlation_id: "abc1234567" }], total: 1, page: 1, page_size: 50 },
  });
  await page.goto("/activity");
  await expect(page.getByText("source.create")).toBeVisible();
  await page.getByLabel("Filter by action prefix").fill("source.");
  await expect.poll(() => rec.some((r) => r.path === "/audit" && r.query.includes("action=source."))).toBe(true);
});

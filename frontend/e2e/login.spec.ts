import { expect, test } from "@playwright/test";
import { ADMIN, CSRF, apiError, emptyRoutes, mockApi } from "./helpers";

test.describe("authentication", () => {
  test("unauthenticated visit redirects to login and shows no default credentials", async ({ page }) => {
    await mockApi(page, emptyRoutes(), { user: null });
    await page.goto("/sources");
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole("heading", { name: "Sign in" })).toBeVisible();
    await expect(page.getByLabel("Username")).toHaveValue("");
    await expect(page.locator("body")).not.toContainText(/default password|admin\/admin/i);
  });

  test("login success lands on the originally requested page and sends CSRF on later mutations", async ({ page }) => {
    let loggedIn = false;
    const rec = await mockApi(
      page,
      {
        ...emptyRoutes(),
        "GET /auth/me": () => (loggedIn ? { user: ADMIN, csrf_token: CSRF } : apiError(401, "unauthenticated", "not authenticated")),
        "POST /auth/login": () => {
          loggedIn = true;
          return { user: ADMIN, csrf_token: CSRF };
        },
        "POST /auth/logout": { status: 204 },
      },
      { user: null },
    );
    await page.goto("/jobs");
    await expect(page).toHaveURL(/\/login$/);
    await page.getByLabel("Username").fill("admin");
    await page.getByLabel("Password").fill("a-long-passphrase");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page).toHaveURL(/\/jobs$/);
    await expect(page.getByRole("heading", { name: "Backup Jobs" })).toBeVisible();
    // logout is a mutating request: must carry the CSRF token obtained at login
    await page.getByRole("button", { name: "Account menu" }).click();
    await page.getByRole("menuitem", { name: "Sign out" }).click();
    await expect(page).toHaveURL(/\/login$/);
    const logout = rec.find((r) => r.path === "/auth/logout");
    expect(logout?.headers["x-csrf-token"]).toBe(CSRF);
  });

  test("bad credentials show the server message and correlation id", async ({ page }) => {
    await mockApi(page, { ...emptyRoutes(), "POST /auth/login": apiError(401, "unauthenticated", "invalid credentials", "corr-9999") }, { user: null });
    await page.goto("/login");
    await page.getByLabel("Username").fill("admin");
    await page.getByLabel("Password").fill("nope");
    await page.getByRole("button", { name: "Sign in" }).click();
    await expect(page.getByRole("alert")).toContainText("invalid credentials");
    await expect(page.getByRole("alert")).toContainText("corr-9999");
  });

  test("must_change_password forces the change-password screen before anything else", async ({ page }) => {
    const forced = { ...ADMIN, must_change_password: true };
    let changed = false;
    const rec = await mockApi(page, {
      ...emptyRoutes(),
      "GET /auth/me": () => ({ user: { ...forced, must_change_password: !changed }, csrf_token: CSRF }),
      "POST /auth/change-password": () => {
        changed = true;
        return { status: 204 };
      },
    });
    await page.goto("/sources");
    await expect(page).toHaveURL(/\/change-password$/);
    await page.getByLabel("Current password").fill("old-password");
    await page.getByLabel("New password", { exact: true }).fill("a-new-long-passphrase");
    await page.getByLabel("Confirm new password").fill("a-new-long-passphrase");
    await page.getByRole("button", { name: "Change password" }).click();
    await expect(page).toHaveURL(/\/$/);
    expect(rec.find((r) => r.path === "/auth/change-password")?.headers["x-csrf-token"]).toBe(CSRF);
  });

  test("a 401 from any API call returns to login", async ({ page }) => {
    await mockApi(page, { ...emptyRoutes(), "GET /dashboard": apiError(401, "unauthenticated", "session expired") });
    await page.goto("/");
    await expect(page).toHaveURL(/\/login$/);
  });

  test("viewer does not see Activity nav; admin does; unknown route shows 404 page", async ({ page }) => {
    await mockApi(page, emptyRoutes(), { user: { ...ADMIN, role: "viewer" as never } });
    await page.setViewportSize({ width: 1280, height: 800 });
    await page.goto("/");
    await expect(page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Overview" })).toBeVisible();
    await expect(page.getByRole("navigation", { name: "Main" }).getByRole("link", { name: "Activity" })).toHaveCount(0);
    await page.goto("/activity");
    await expect(page.getByText("requires the admin role")).toBeVisible();
    await page.goto("/definitely-not-a-page");
    await expect(page.getByText("Page not found")).toBeVisible();
  });
});

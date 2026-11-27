import { expect, test } from "@playwright/test";
import { apiError, CSRF, jobDetailFixture, jobFixture, mockApi, resp, sourceFixture } from "./helpers";

const KEY = { known_hosts_line: "10.0.0.5 ssh-ed25519 AAAAC3Nza", fingerprint: "SHA256:0123456789abcdef", type: "ssh-ed25519", bits: 256 };

test("create a source through the guided wizard, save disabled and run a connection test", async ({ page }) => {
  let polls = 0;
  const rec = await mockApi(page, {
    "GET /sources": [],
    "POST /sources/discover-host-key": { host: "10.0.0.5", port: 22, keys: [KEY] },
    "POST /sources": () => resp(201, sourceFixture({ enabled: false })),
    "POST /sources/:id/test": () => resp(202, jobFixture({ id: "testjob1", kind: "connection_test", state: "QUEUED" })),
    "GET /jobs/:id": () => {
      polls += 1;
      return polls < 2
        ? jobDetailFixture({ id: "testjob1", kind: "connection_test", state: "PREFLIGHT" })
        : jobDetailFixture({
            id: "testjob1", kind: "connection_test", state: "COMPLETED",
            result: { ok: true, checks: [{ name: "ssh connect", ok: true, detail: "connected", severity: "error" }, { name: "disk space", ok: false, detail: "low", severity: "warning" }] },
          });
    },
  });

  await page.goto("/sources/new");
  await expect(page.getByRole("heading", { name: "Add source" })).toBeVisible();

  // validation blocks progress
  await page.getByRole("button", { name: /^Next/ }).click();
  await expect(page.getByRole("alert").first()).toBeVisible();

  await page.getByLabel("Source ID").fill("prod-01");
  await page.getByLabel("Display name").fill("Production 01");
  await page.getByLabel("SSH host").fill("10.0.0.5");
  await page.getByLabel("SSH username").fill("backup");
  await page.getByLabel("SSH private key").fill("-----BEGIN OPENSSH PRIVATE KEY-----\nabc\n-----END OPENSSH PRIVATE KEY-----");

  // host key flow: cannot adopt before ticking the out-of-band verification
  await page.getByRole("button", { name: "Discover host key" }).click();
  await expect(page.getByText(KEY.fingerprint)).toBeVisible();
  await expect(page.getByRole("button", { name: "Use this key" })).toBeDisabled();
  await page.getByRole("checkbox", { name: /verified this fingerprint/ }).click();
  await page.getByRole("button", { name: "Use this key" }).click();
  await expect(page.getByLabel(/Trusted host key/)).toHaveValue(KEY.known_hosts_line);
  await page.getByRole("button", { name: /^Next/ }).click();

  // databases
  await page.getByLabel("Back up PostgreSQL databases from this server").click();
  await page.getByLabel("PostgreSQL username").fill("backup_user");
  await page.getByRole("button", { name: "Add database" }).click();
  await page.locator("#db-0").fill("appdb");
  await page.getByRole("button", { name: /^Next/ }).click();

  // directories
  await page.getByRole("button", { name: "Add directory" }).click();
  await page.locator("#dir-n-0").fill("media");
  await page.locator("#dir-p-0").fill("../etc");
  await page.getByRole("button", { name: /^Next/ }).click();
  await expect(page.getByText("Must be an absolute path")).toBeVisible();
  await page.locator("#dir-p-0").fill("/var/www/media/");
  await page.getByRole("button", { name: /^Next/ }).click();

  // schedule, storage & verification
  await page.getByLabel("Timezone (IANA)").fill("Asia/Tehran");
  await page.getByRole("button", { name: /^Next/ }).click();
  await expect(page.getByRole("heading", { name: "Retention (snapshots kept)" })).toBeVisible();
  await page.getByRole("button", { name: /^Next/ }).click();

  // review & save (disabled by default)
  await expect(page.getByLabel("Save disabled until tested")).toBeChecked();
  await expect(page.getByTestId("config-preview")).not.toContainText("BEGIN OPENSSH");
  await expect(page.getByRole("button", { name: "Test connection" })).toBeDisabled();
  await page.getByRole("button", { name: "Save source" }).click();
  await expect(page.getByText("stored ✓").first()).toBeVisible();

  const post = rec.find((r) => r.method === "POST" && r.path === "/sources");
  expect(post).toBeTruthy();
  expect(post!.headers["x-csrf-token"]).toBe(CSRF);
  const body = post!.body as { config: Record<string, unknown>; private_key?: string; known_hosts?: string };
  expect(body.config.enabled).toBe(false);
  expect(body.private_key).toContain("BEGIN OPENSSH");
  expect(body.known_hosts).toContain("ssh-ed25519");
  expect(JSON.stringify(body.config)).not.toMatch(/private_key_path|known_hosts_path|password_file/);

  await page.getByRole("button", { name: "Test connection" }).click();
  await expect(page.getByTestId("test-result")).toBeVisible();
  const items = page.getByTestId("check-item");
  await expect(items).toHaveCount(2);
  await expect(items.first()).toContainText("ssh connect");
  await expect(page.getByRole("button", { name: "Enable source" })).toBeVisible();
});

test("server-side validation errors send the user back to the offending step", async ({ page }) => {
  await mockApi(page, {
    "GET /sources/:id": sourceFixture(),
    "PUT /sources/:id": () =>
      apiError(422, "validation_error", "request validation failed", "cid-422", [{ loc: ["body", "config", "ssh", "host"], msg: "invalid host" }]),
  });
  await page.goto("/sources/prod-01/edit");
  await expect(page.getByLabel(/SSH private key/)).toHaveValue("");
  await expect(page.getByText("stored ✓").first()).toBeVisible();
  for (let i = 0; i < 5; i++) await page.getByRole("button", { name: /^Next/ }).click();
  await page.getByRole("button", { name: "Save changes" }).click();
  await expect(page.getByText("invalid host").first()).toBeVisible();
  await expect(page.getByLabel("SSH host")).toBeVisible();
});

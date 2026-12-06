import { expect, test } from "@playwright/test";
import { jobFixture, mockApi, resp, sourceFixture } from "./helpers";

const issue = (code: string, message: string, severity = "warning") => ({ code, message, severity });
const bad = {
  ok: false, revision: 1, databases: [],
  directories: [{ name: "media", remote_path: "/srv/media/", files: 0, bytes: 0, excluded_files: 2, excluded_bytes: 30, top_level: [] }],
  issues: [issue("excludes_remove_everything", "media: the exclude patterns remove all 2 files, so a backup would capture nothing", "error")],
};
const good = { ...bad, ok: true, issues: [], directories: [{ name: "media", remote_path: "/srv/media/", files: 4, bytes: 315, excluded_files: 1, excluded_bytes: 50, top_level: [{ name: "photos", files: 3 }] }] };

function setup(preview: unknown, confirmed: unknown = null) {
  return {
    source_id: "prod-01", revision: 1, complete: false, coverage_confirmed: confirmed,
    issues: confirmed ? [issue("no_offsite", "No offsite repository is assigned: every copy of this source lives on this one host.")] : [issue("coverage_unconfirmed", "What this source captures has not been reviewed: run the preview and confirm coverage.")],
    preview: preview ? { job_id: "pv1", state: "COMPLETED", finished_at: "2026-12-06T03:00:00Z", stale: false, ok: (preview as { ok: boolean }).ok, result: preview } : null,
  };
}

test("a preview that finds excludes removing everything cannot be confirmed", async ({ page }) => {
  await mockApi(page, { "GET /sources": [sourceFixture()], "GET /sources/:id/setup": setup(bad) });
  await page.goto("/sources");
  await page.getByRole("button", { name: "Setup check for Production 01" }).click();
  const dlg = page.getByTestId("setup-check");
  await expect(dlg.getByText(/exclude patterns remove all 2 files/)).toBeVisible();
  await expect(dlg.getByText(/2 files \(30 B\) are excluded and will NOT be backed up/)).toBeVisible();
  await expect(dlg.getByRole("button", { name: /confirm coverage/ })).toBeDisabled();
});

test("run a preview, review the coverage and confirm it", async ({ page }) => {
  let confirmed = false;
  let previewed = false;
  const rec = await mockApi(page, {
    "GET /sources": [sourceFixture()],
    "GET /sources/:id/setup": () => resp(200, setup(previewed ? good : null, confirmed ? { by: "admin", at: "2026-12-06T03:05:00Z" } : null)),
    "POST /sources/:id/preview": () => { previewed = true; return resp(202, jobFixture({ id: "pv1", kind: "source_preview", state: "QUEUED" })); },
    "POST /sources/:id/coverage/confirm": () => { confirmed = true; return resp(200, { revision: 1 }); },
  });
  await page.goto("/sources");
  await page.getByRole("button", { name: "Setup check for Production 01" }).click();
  await expect(page.getByText(/has not been reviewed/)).toBeVisible();
  await page.getByRole("button", { name: "Run coverage preview" }).click();
  const result = page.getByTestId("preview-result");
  await expect(result.getByText("4 files · 315 B")).toBeVisible();
  await expect(result.getByText(/Top level: photos \(3\)/)).toBeVisible();
  await result.getByRole("button", { name: /confirm coverage/ }).click();
  await expect(page.getByText("coverage confirmed by admin")).toBeVisible();
  expect(rec.some((r) => r.method === "POST" && r.path === "/sources/prod-01/coverage/confirm")).toBe(true);
});

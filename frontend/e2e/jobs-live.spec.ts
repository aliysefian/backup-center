import { expect, test } from "@playwright/test";
import { CSRF, jobDetailFixture, jobFixture, mockApi, mockSse, page as pg, resp, sourceFixture, sse, apiError } from "./helpers";

const JOB = "job12345-aaaa-bbbb-cccc-000000000001";

test.describe("jobs", () => {
  test("manual run navigates to the live job page and streams logs", async ({ page }) => {
    const running = jobDetailFixture({ state: "FILE_TRANSFER", finished_at: null, bytes_total: null, bytes_done: 2048, speed_bps: 1024, snapshot_id: null, integrity_status: "pending", restore_status: "pending", eta_seconds: null, stage_durations: { PREFLIGHT: 2 } });
    const rec = await mockApi(page, {
      "GET /dashboard": { sources: [{ id: "prod-01", name: "Production 01", protection: "unproven", last_verified_at: null, last_verified_age_seconds: null, last_snapshot_id: null, restore_test_status: "not_tested", next_run_at: null, health: "ok", failing: false, last_failure: null, resources: { databases: 1, directories: 1 }, objectives: { rpo_hours: 30, rpo_met: true, rto_minutes: null, observed_rto_seconds: null, rto_met: null }, last_drill: null }], active_jobs: [], recent_failures: [], storage: { total: 1e12, free: 5e11, used: 5e11, ok: true }, storage_mode: "restic", host_backup_root: "/srv/backups", calendar: {}, alerts: [], heartbeats: { worker_age_seconds: 1, scheduler_age_seconds: 1 } },
      "GET /sources": [sourceFixture()],
      "POST /sources/:id/run": () => resp(202, jobFixture({ id: JOB, state: "QUEUED", finished_at: null })),
      "GET /jobs/:id": running,
    });
    await mockSse(
      page,
      JOB,
      sse([
        { id: 1, event: "log", data: { id: 1, ts: "2026-11-27T00:00:01Z", level: "INFO", message: "preflight ok" } },
        { id: 2, event: "log", data: { id: 2, ts: "2026-11-27T00:00:02Z", level: "WARNING", message: "slow link" } },
        { id: 3, event: "log", data: { id: 3, ts: "2026-11-27T00:00:03Z", level: "ERROR", message: "retrying chunk" } },
        { event: "job", data: { state: "FILE_TRANSFER", bytes_done: 4096, bytes_total: null, speed_bps: 2048 } },
        { id: 4, event: "end", data: { state: "FILE_TRANSFER", bytes_done: 4096, bytes_total: null, speed_bps: 2048 } },
      ]),
    );
    await page.goto("/");
    await page.getByRole("button", { name: /Run Backup/ }).click();
    await expect(page).toHaveURL(new RegExp(`/jobs/${JOB}`));
    const run = rec.find((r) => r.method === "POST" && r.path === "/sources/prod-01/run");
    expect(run?.headers["x-csrf-token"]).toBe(CSRF);

    const log = page.getByRole("log", { name: "Job log" });
    await expect(log).toContainText("preflight ok");
    await expect(log).toContainText("retrying chunk");
    // progress is indeterminate because bytes_total is unknown, and no ETA is shown
    await expect(page.getByRole("progressbar", { name: "Overall progress" })).toHaveAttribute("data-indeterminate", "true");
    await expect(page.getByText("ETA", { exact: true })).toHaveCount(0);

    // level filter and search
    await page.getByRole("button", { name: "INFO", exact: true }).click();
    await expect(log).not.toContainText("preflight ok");
    await expect(log).toContainText("slow link");
    await page.getByLabel("Search logs").fill("chunk");
    await expect(log).not.toContainText("slow link");
    await expect(log).toContainText("retrying chunk");
    await expect(page.getByTestId("stream-status")).toHaveAttribute("data-status", "ended");
  });

  test("cancel requires confirmation and sends CSRF", async ({ page }) => {
    const rec = await mockApi(page, {
      "GET /jobs/:id": jobDetailFixture({ id: JOB, state: "DATABASE_BACKUP", finished_at: null, snapshot_id: null }),
      "POST /jobs/:id/cancel": () => resp(200, jobFixture({ cancel_requested: true, state: "DATABASE_BACKUP" })),
    });
    await mockSse(page, JOB, sse([{ id: 1, event: "end", data: {} }]));
    await page.goto(`/jobs/${JOB}`);
    await page.getByRole("button", { name: "Cancel job" }).click();
    await page.getByRole("dialog").getByRole("button", { name: "Cancel job" }).click();
    await expect.poll(() => rec.some((r) => r.path === `/jobs/${JOB}/cancel`)).toBe(true);
    expect(rec.find((r) => r.path.endsWith("/cancel"))?.headers["x-csrf-token"]).toBe(CSRF);
  });

  test("failed job shows the error panel and Retry navigates to the new job", async ({ page }) => {
    await mockApi(page, {
      "GET /jobs/:id": ({ params }: { params: Record<string, string> }) =>
        params.id === JOB ? jobDetailFixture({ id: JOB, state: "FAILED", error: { code: "ssh_timeout", message: "SSH connection timed out" }, snapshot_id: null, transitions: [{ from: "QUEUED", to: "PREFLIGHT", at: "2026-11-27T00:00:00Z", note: null }] }) : jobDetailFixture({ id: params.id, state: "QUEUED", finished_at: null }),
      "POST /jobs/:id/retry": () => resp(202, jobFixture({ id: "job-new-0000", state: "QUEUED" })),
    });
    await mockSse(page, JOB, sse([{ event: "end", data: {} }]));
    await mockSse(page, "job-new-0000", sse([{ event: "end", data: {} }]));
    await page.goto(`/jobs/${JOB}`);
    await expect(page.getByTestId("job-error")).toContainText("SSH connection timed out");
    await page.getByRole("button", { name: "Retry" }).click();
    await expect(page).toHaveURL(/job-new-0000/);
  });

  test("jobs list filters, empty and error states", async ({ page }) => {
    let calls: string[] = [];
    await mockApi(page, {
      "GET /sources": [sourceFixture()],
      "GET /jobs": ({ url }: { url: URL }) => {
        calls.push(url.search);
        if (url.searchParams.get("trigger") === "api") return pg([]);
        return pg([jobFixture(), jobFixture({ id: "job99999-aaaa-bbbb-cccc-000000000002", state: "FAILED", integrity_status: "not_tested", restore_status: "not_tested" })]);
      },
    });
    await page.goto("/jobs");
    await expect(page.getByTestId("job-row")).toHaveCount(2);
    // an untested restore must not be rendered green
    await expect(page.getByTestId("job-row").nth(1).locator('[data-status="not_tested"] [data-tone="neutral"]').first()).toBeVisible();
    await page.getByRole("combobox", { name: "Trigger" }).click();
    await page.getByRole("option", { name: "Api" }).click();
    await expect(page.getByText("No jobs match these filters")).toBeVisible();
    expect(calls.some((c) => c.includes("trigger=api"))).toBe(true);
    calls = [];
  });

  test("jobs list API error is actionable", async ({ page }) => {
    await mockApi(page, { "GET /sources": [], "GET /jobs": () => apiError(500, "internal_error", "internal server error", "abc123def") });
    await page.goto("/jobs");
    await expect(page.getByRole("alert")).toContainText("abc123def");
  });
});

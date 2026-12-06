import type { Page, Route } from "@playwright/test";

/**
 * Test-only API mocking. The application itself contains NO mock data; every spec that uses these helpers
 * intercepts /api/v1 requests with page.route.
 */
export type Handler = unknown | ((req: { url: URL; method: string; body: unknown; params: Record<string, string>; headers: Record<string, string> }) => unknown | Response409);
type Response409 = { status: number; body?: unknown; headers?: Record<string, string>; raw?: string; contentType?: string };

export const resp = (status: number, body?: unknown, extra: Partial<Response409> = {}): Response409 => ({ status, body, ...extra });
export const apiError = (status: number, code: string, message: string, correlation_id = "cid-test-1234", details: unknown = null) =>
  resp(status, { error: { code, message, correlation_id, details } });

export const ADMIN = { id: "u1", username: "admin", role: "admin", active: true, must_change_password: false, last_login_at: "2026-11-27T08:00:00Z" };
export const OPERATOR = { ...ADMIN, id: "u2", username: "ops", role: "operator" };
export const VIEWER = { ...ADMIN, id: "u3", username: "view", role: "viewer" };
export const CSRF = "csrf-token-abc";

export interface Recorded {
  method: string;
  path: string;
  query: string;
  headers: Record<string, string>;
  body: unknown;
}

function matchPattern(pattern: string, path: string): Record<string, string> | null {
  const a = pattern.split("/").filter(Boolean);
  const b = path.split("/").filter(Boolean);
  if (a.length !== b.length) return null;
  const params: Record<string, string> = {};
  for (let i = 0; i < a.length; i++) {
    if (a[i].startsWith(":")) params[a[i].slice(1)] = decodeURIComponent(b[i]);
    else if (a[i] !== b[i]) return null;
  }
  return params;
}

/**
 * routes: { "GET /sources": [...], "POST /sources/:id/run": ({params}) => resp(202, {...}) }
 * Unmocked requests get a 404 error envelope so missing mocks fail loudly. Returns the list of recorded requests.
 * By default /auth/me returns the admin user; pass `user: null` for a logged-out session (401).
 */
export async function mockApi(page: Page, routes: Record<string, Handler> = {}, opts: { user?: typeof ADMIN | null } = {}): Promise<Recorded[]> {
  const recorded: Recorded[] = [];
  const user = opts.user === undefined ? ADMIN : opts.user;
  const table: Record<string, Handler> = {
    "GET /auth/me": user ? { user, csrf_token: CSRF } : () => apiError(401, "unauthenticated", "not authenticated"),
    ...routes,
  };
  await page.route("**/api/v1/**", async (route: Route) => {
    const req = route.request();
    const url = new URL(req.url());
    const path = url.pathname.replace(/^\/api\/v1/, "");
    const method = req.method();
    let body: unknown = undefined;
    try {
      body = req.postDataJSON();
    } catch {
      body = undefined;
    }
    recorded.push({ method, path, query: url.search, headers: req.headers(), body });
    let handler: Handler | undefined;
    let params: Record<string, string> = {};
    for (const [key, h] of Object.entries(table)) {
      const [m, pattern] = key.split(" ");
      if (m !== method) continue;
      const p = matchPattern(pattern, path);
      if (p) {
        handler = h;
        params = p;
        // exact (non-parameterised) routes win, keep scanning only when this one has params
        if (Object.keys(p).length === 0) break;
      }
    }
    if (handler === undefined) {
      const e = apiError(404, "not_found", `no mock for ${method} ${path}`);
      return route.fulfill({ status: 404, contentType: "application/json", body: JSON.stringify(e.body) });
    }
    const out = typeof handler === "function" ? await (handler as (r: unknown) => unknown)({ url, method, body, params, headers: req.headers() }) : handler;
    if (out && typeof out === "object" && "status" in out && typeof (out as Response409).status === "number") {
      const r = out as Response409;
      return route.fulfill({
        status: r.status,
        contentType: r.contentType ?? "application/json",
        headers: r.headers,
        body: r.raw ?? (r.body === undefined ? undefined : JSON.stringify(r.body)),
      });
    }
    return route.fulfill({ status: 200, contentType: "application/json", body: JSON.stringify(out) });
  });
  return recorded;
}

/** Build an SSE body string. */
export function sse(events: { id?: number; event: string; data: unknown }[]): string {
  return "retry: 500\n\n" + events.map((e) => `${e.id !== undefined ? `id: ${e.id}\n` : ""}event: ${e.event}\ndata: ${JSON.stringify(e.data)}\n\n`).join("");
}

/** Intercept the job event stream (EventSource) for a job id. */
export async function mockSse(page: Page, jobId: string, body: string) {
  await page.route(`**/api/v1/jobs/${jobId}/events**`, (route) =>
    route.fulfill({ status: 200, headers: { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" }, body }),
  );
}

export const page = <T>(items: T[], extra: { page?: number; page_size?: number; total?: number } = {}) => ({ items, total: extra.total ?? items.length, page: extra.page ?? 1, page_size: extra.page_size ?? 50 });

export function sourceFixture(over: Record<string, unknown> = {}) {
  return {
    id: "prod-01",
    name: "Production 01",
    enabled: true,
    revision: 3,
    config: {
      id: "prod-01",
      name: "Production 01",
      enabled: true,
      ssh: { host: "10.0.0.5", port: 22, username: "backup", strict_host_key_checking: true, connect_timeout: 30, remote_tmp_dir: "/var/tmp" },
      postgresql: {
        mode: "host", host: "127.0.0.1", port: 5432, username: "backup_user", compression: 6, backup_globals: true, globals_role_passwords: false,
        docker_container: null, sequential: true, nice: 10,
        databases: [{ name: "appdb", enabled: true, required: true, required_schemas: [], required_tables: [], required_extensions: [], min_row_counts: {}, queries: [], media_references: [] }],
      },
      directories: [{ name: "media", remote_path: "/var/www/media/", required: true, incremental: true, excludes: [], symlinks: "skip", bandwidth_limit_kbps: null, timeout_seconds: 600, verify_archives: true }],
      schedule: { enabled: true, times: ["03:00"], timezone: "Asia/Tehran", misfire_policy: "run_once" },
      verification: { checksum: "sha256", verify_file_count: true, verify_file_size: true, verify_archives: true, database_restore_test: true, max_unstable_retries: 2, fail_on_unstable: false },
      retention: { daily: 14, weekly: 8, monthly: 12, yearly: 2 },
      consistency: { mode: "best_effort", freeze_command: [], unfreeze_command: [], snapshot_command: [], snapshot_release_command: [] },
    },
    health: "ok",
    health_detail: null,
    health_checked_at: "2026-11-27T01:00:00Z",
    next_run_at: "2026-11-28T03:00:00Z",
    last_verified_at: "2026-11-27T00:00:00Z",
    secrets: { private_key_present: true, known_hosts_present: true, postgres_password_present: true },
    ...over,
  };
}

export function jobFixture(over: Record<string, unknown> = {}) {
  return {
    id: "job12345-aaaa-bbbb-cccc-000000000001", kind: "backup", source_id: "prod-01", trigger: "manual", state: "COMPLETED",
    created_at: "2026-11-27T00:00:00Z", started_at: "2026-11-27T00:00:05Z", finished_at: "2026-11-27T00:12:05Z", attempt: 1, retry_count: 0,
    bytes_done: 1_500_000_000, bytes_total: 1_500_000_000, speed_bps: null, size_bytes: 1_500_000_000, integrity_status: "passed", restore_status: "passed",
    snapshot_id: "snap0001-aaaa-bbbb-cccc-000000000001", error: null, warnings: [], cancel_requested: false, requested_by: "admin", ...over,
  };
}

export function jobDetailFixture(over: Record<string, unknown> = {}) {
  return {
    ...jobFixture(), config_revision: 3, params: {}, stage_durations: { PREFLIGHT: 2, DATABASE_BACKUP: 120, FILE_TRANSFER: 400 }, result: null, report_path: null,
    available_at: "2026-11-27T00:00:00Z", resources: [], transitions: [], elapsed_seconds: 720, eta_seconds: null, ...over,
  };
}

export function snapshotFixture(over: Record<string, unknown> = {}) {
  return {
    id: "snap0001-aaaa-bbbb-cccc-000000000001", source_id: "prod-01", job_id: "job12345-aaaa-bbbb-cccc-000000000001", created_at: "2026-11-27T00:12:00Z", storage_mode: "restic",
    restic_snapshot_id: "abcdef12", verified_path: "prod-01/2026/11/27/x", logical_size: 1_500_000_000, file_count: 1234, pinned: false, status: "verified", consistency_mode: "best_effort",
    verification: { transfer_complete: true, checksum_passed: true, archive_valid: true, restore_test_passed: false, restore_test_status: "not_tested" }, ...over,
  };
}

export const dashboardFixture = (over: Record<string, unknown> = {}) => ({
  sources: [
    {
      id: "prod-01", name: "Production 01", protection: "unproven", last_verified_at: "2026-11-27T00:12:00Z", last_verified_age_seconds: 3600, last_snapshot_id: "snap0001-aaaa-bbbb-cccc-000000000001",
      restore_test_status: "not_tested", next_run_at: "2026-11-28T03:00:00Z", health: "ok", failing: false, last_failure: null, resources: { databases: 1, directories: 1 }, objectives: { rpo_hours: 30, rpo_met: true, rto_minutes: null, observed_rto_seconds: null, rto_met: null }, last_drill: null,
    },
  ],
  active_jobs: [], recent_failures: [], storage: { total: 500_000_000_000, free: 400_000_000_000, used: 100_000_000_000, ok: true }, storage_mode: "restic",
  host_backup_root: "/srv/backups", calendar: { "2026-11-26": { COMPLETED: 1 }, "2026-11-27": { COMPLETED: 1 } }, alerts: [], heartbeats: { worker_age_seconds: 5, scheduler_age_seconds: 5 }, ...over,
});

/** Baseline routes returning empty collections so any page can render. */
export const emptyRoutes = (): Record<string, Handler> => ({
  "GET /dashboard": { ...dashboardFixture(), sources: [] },
  "GET /sources": [],
  "GET /jobs": page([]),
  "GET /snapshots": page([]),
  "GET /integrity": { sources: [], legend: ["passed", "failed", "pending", "not_tested", "not_applicable", "warning"] },
  "GET /recovery": page([]),
  "GET /schedules": [],
  "GET /settings": {
    application: { timezone: "UTC", default_schedule: "03:00", demo_mode: false }, defaults: {}, runtime: { max_parallel_jobs: 1, retry_attempts: 3, restore_test_enabled: true, freshness_hours: 30 },
    infrastructure: [], security: { session_hours: 12, cookie_secure: false, login_max_attempts: 5, allow_production_restore: false },
  },
  "GET /storage": {
    mode: "restic", host_backup_root: "/srv/backups", container_paths: { verified: "/backups/verified" }, mount_ok: true, mount_error: null,
    filesystem: { total: 500_000_000_000, free: 400_000_000_000, used: 100_000_000_000 }, logical_backup_bytes: 0, repository_bytes: 0, verified_dir_bytes: 0, quarantine_bytes: 0,
    staging_bytes: 0, recovery_bytes: 0, deduplication: { ratio: null, logical_bytes: 0, physical_bytes: 0, note: "" }, growth: [], retention: {}, maintenance: {}, alerts: [], marker: "m",
  },
  "GET /audit": page([], { page_size: 100 }),
  "GET /notifications": { policy: { events: {}, dedup_window_minutes: 360, providers: { email: { enabled: false, host: "", port: 587, starttls: true, username: "", password_file: "", from: "", to: [] }, telegram: { enabled: false, bot_token_file: "", chat_id: "" }, webhook: { enabled: false, url: "", secret_file: "" } }, events_catalog: {} }, alerts: [] },
  "GET /users": [ADMIN],
});

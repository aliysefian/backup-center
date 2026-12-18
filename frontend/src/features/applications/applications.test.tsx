import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { setCsrfToken } from "@/api/client";
import type { AppOverviewItem, ExecutionDetail, ExecutionStage, Source, StageName } from "@/api/types";
import { sourceFixture } from "../../../e2e/helpers";
import { ConsistencyChip, VerificationClassChip } from "./classes";
import { ExecutionTimeline, stageDisplay } from "./ExecutionTimeline";
import { GitLabWizard } from "./GitLabWizard";
import { SKIP_COMPONENTS, applyDiscovery, buildBody, emptyDraft, fromSource, stepErrors } from "./gitlabDraft";
import { AppCard, DurationTrend } from "@/pages/ApplicationsPage";

const wrap = (ui: React.ReactElement) => (
  <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
    <MemoryRouter>{ui}</MemoryRouter>
  </QueryClientProvider>
);

const NAMES: StageName[] = ["preflight", "lock", "generate", "artifacts", "config", "transfer", "verify", "commit", "cleanup"];
const stage = (name: StageName, over: Partial<ExecutionStage> = {}): ExecutionStage => ({ name, status: "pending", attempts: 0, reused: false, reuse_count: 0, duration_s: null, started_at: null, finished_at: null, retry_reason: null, error: null, ...over });
const execution = (over: Partial<Record<StageName, Partial<ExecutionStage>>> = {}, extra: Partial<ExecutionDetail> = {}): ExecutionDetail => ({
  execution_id: "e1", job_id: "e1", source_id: "gitlab", provider: "gitlab", status: "running",
  stages: NAMES.map((n) => stage(n, over[n])), remote: { generation_runs: 1, exit_code: 0, launched_at: null, finished_at: null, quiesce_active: false, state: "finished" },
  artifacts: [{ name: "gitlab-backup.tar", kind: "application_archive", size: 5_000_000, sha256: "a".repeat(64), sensitive: false }, { name: "gitlab-config.tar", kind: "configuration", size: 2048, sha256: "b".repeat(64), sensitive: true }],
  application: { version: "17.5.2", edition: "ce" }, remote_cleaned: false, ...extra,
});

describe("consistency and verification classes", () => {
  it("never shows green unless the backup was restore verified", () => {
    const tones = (v: string) => {
      const { container, unmount } = render(<VerificationClassChip value={v as never} />);
      const t = container.querySelector("[data-tone]")!.getAttribute("data-tone");
      unmount();
      return t;
    };
    expect(tones("RESTORE_VERIFIED")).toBe("success");
    for (const v of ["NOT_VERIFIED", "CHECKSUM_VERIFIED", "STRUCTURE_VERIFIED"]) expect(tones(v)).not.toBe("success");
    expect(tones("VERIFICATION_FAILED")).toBe("danger");
  });
  it("labels native backups as not atomic and unknown history as unknown", () => {
    render(<><ConsistencyChip value="APPLICATION_NATIVE" /><ConsistencyChip value={undefined} /></>);
    expect(screen.getByText("Application-native")).toHaveAttribute("title", expect.stringMatching(/Not an atomic snapshot/));
    expect(screen.getByText("Consistency unknown")).toBeInTheDocument();
  });
});

describe("ExecutionTimeline", () => {
  it("shows reused stages and the transfer retry reason after an interruption", () => {
    const e = execution({
      preflight: { status: "completed", attempts: 2, duration_s: 3 }, lock: { status: "completed", attempts: 1, duration_s: 1 },
      generate: { status: "completed", attempts: 1, reused: true, reuse_count: 1, duration_s: 600 }, artifacts: { status: "completed", attempts: 1, reused: true, reuse_count: 1 },
      config: { status: "completed", attempts: 1, reused: true, reuse_count: 1 },
      transfer: { status: "running", attempts: 3, retry_reason: "rsync failed (exit 255): connection unexpectedly closed" },
    }, { remote: { generation_runs: 1, exit_code: 0, launched_at: null, finished_at: null, quiesce_active: false, state: "reused" } });
    render(<ExecutionTimeline execution={e} jobActive />);
    const row = (n: string) => document.querySelector(`[data-stage="${n}"]`) as HTMLElement;
    expect(row("generate")).toHaveAttribute("data-display", "reused");
    expect(within(row("generate")).getByText("Reused")).toBeInTheDocument();
    expect(row("transfer")).toHaveAttribute("data-display", "retrying");
    expect(within(row("transfer")).getByText(/Retrying \(attempt 3\)/)).toBeInTheDocument();
    expect(within(row("transfer")).getByText(/connection unexpectedly closed/)).toBeInTheDocument();
    expect(screen.getByText(/generated 1×/)).toBeInTheDocument();
    expect(screen.getByText(/Finished earlier, reused \(not generated again\)/)).toBeInTheDocument();
    expect(row("verify")).toHaveAttribute("data-display", "pending");
  });
  it("does not invent progress: no percentage for the GitLab backup, real bytes for the transfer", () => {
    const e = execution({ generate: { status: "running", attempts: 1 } });
    const { rerender } = render(<ExecutionTimeline execution={e} jobActive />);
    expect(screen.getByText(/does not report progress/)).toBeInTheDocument();
    expect(screen.queryByRole("progressbar")).toBeNull();
    const t = execution({ transfer: { status: "running", attempts: 1 } });
    const res = [{ kind: "application", name: "gitlab-backup.tar", bytes_done: 2_500_000, bytes_total: 5_000_000 }] as never;
    rerender(<ExecutionTimeline execution={t} jobActive resources={res} />);
    expect(screen.getByRole("progressbar", { name: "Transfer progress" })).toHaveAttribute("aria-valuenow", "50");
  });
  it("shows retrying only while the job can still continue; a finished job's failed stage is failed", () => {
    const failed = stage("transfer", { status: "failed", attempts: 2, error: { code: "transient", message: "x", transient: true } });
    expect(stageDisplay(failed, true).key).toBe("retrying");
    expect(stageDisplay(failed, false).key).toBe("failed");
    expect(stageDisplay(stage("verify", { status: "failed", error: { transient: false, message: "bad archive" } }), true).key).toBe("failed");
  });
  it("flags artifacts that contain secrets and never prints secret content", () => {
    render(<ExecutionTimeline execution={execution()} jobActive={false} />);
    expect(screen.getByText("contains secrets")).toBeInTheDocument();
    expect(screen.getByText(/sha256 bbbbbbbbbbbb…/)).toBeInTheDocument();
  });
});

describe("gitlab draft", () => {
  it("validates identifiers, paths and the required SSH key like the backend", () => {
    const d = emptyDraft();
    expect(Object.keys(stepErrors(0, d, false))).toEqual(expect.arrayContaining(["id", "name", "hostSourceId", "host", "username"]));
    const ok = { ...d, id: "gitlab", name: "GitLab", serverMode: "new" as const, ssh: { ...d.ssh, host: "h", username: "u" } };
    expect(stepErrors(0, ok, false).private_key).toMatch(/private key is required/i);
    expect(stepErrors(0, ok, true).private_key).toBeUndefined(); // editing keeps the stored key
    expect(stepErrors(1, { ...d, container: "x; reboot" }, false).container).toBeTruthy();
    expect(stepErrors(1, { ...d, backup_path: "/var/../etc" }, false).backup_path).toBeTruthy();
    expect(stepErrors(1, { ...d, deployment: "docker-compose", compose_file: "relative.yml" }, false).compose_file).toBeTruthy();
    expect(stepErrors(2, { ...d, extra_files: "/srv/ok\nrelative" }, false).extra_files).toMatch(/Line 2/);
    expect(stepErrors(4, { ...d, times: [] }, false).times).toBeTruthy();
  });
  it("builds a body that reuses a registered server's credential paths and sends no secrets", () => {
    const host = sourceFixture({ id: "host-1" }) as unknown as Source;
    (host.config.ssh as Record<string, unknown>).private_key_path = "/app/data/secrets/host-1/ssh_key";
    (host.config.ssh as Record<string, unknown>).known_hosts_path = "/app/data/secrets/host-1/known_hosts";
    const d = { ...emptyDraft(), id: "gitlab", name: "GitLab", hostSourceId: "host-1", skip: ["registry"], extra_files: "/opt/gitlab/.env\n", ssh: { host: "10.0.0.5", port: 22, username: "backup", remote_tmp_dir: "/var/tmp", connect_timeout: 30 } };
    const body = buildBody(d, { enabled: true, hostSource: host });
    expect(body).not.toHaveProperty("private_key");
    expect(body.config.ssh).toMatchObject({ private_key_path: "/app/data/secrets/host-1/ssh_key", known_hosts_path: "/app/data/secrets/host-1/known_hosts", strict_host_key_checking: true });
    expect(body.config.application).toMatchObject({ type: "gitlab", deployment: "docker", container: "gitlab", skip: ["registry"], extra_files: ["/opt/gitlab/.env"], consistency: "none" });
    expect(body.config).not.toHaveProperty("postgresql");
    expect(SKIP_COMPONENTS).toContain("registry");
  });
  it("keeps settings of an edited source that the wizard does not expose", () => {
    const s = sourceFixture() as unknown as Source;
    s.config.postgresql = null;
    s.config.directories = [];
    s.config.application = { type: "gitlab", deployment: "docker", container: "gitlab", compose_file: null, compose_project_directory: null, compose_project: null, compose_service: null, backup_path: "/var/opt/gitlab/backups", config_path: "/etc/gitlab", strategy: "default", skip: [], extra_files: [], include_config: true, consistency: "none", remove_remote_artifact: true, backup_timeout_seconds: 7200, transfer_timeout_seconds: 3600, stage_retry_attempts: 5, stage_retry_base_seconds: 30, acknowledged_dependencies: ["external-redis"], hooks: { before_backup: [{ name: "pause", argv: ["/bin/true"], timeout_seconds: 5, on_failure: "fail" }] }, restore_verification: { host_source: "restore-host", work_dir: "/var/lib/bc-restore", image: null, pull_image: true, memory: "6g", cpus: 2, startup_timeout_seconds: 1800, restore_timeout_seconds: 7200, min_free_gb: 20, sample_projects: 3 }, capture_inventory: true };
    const body = buildBody(fromSource(s), { enabled: true });
    expect(body.config.application).toMatchObject({ backup_timeout_seconds: 7200, stage_retry_attempts: 5, hooks: { before_backup: [{ name: "pause" }] }, restore_verification: { host_source: "restore-host" }, acknowledged_dependencies: ["external-redis"] });
  });
  it("switching to compose clears the container and discovery fills the suggested values", () => {
    const d = applyDiscovery(emptyDraft(), { container: "gl", container_id: "abc", image: "gitlab/gitlab-ce:17.5.2-ce.0", edition: "CE", version: "17.5.2", state: "running", health: "healthy", deployment_type: "docker-compose", compose: { project: "p", service: "gitlab", working_dir: "/opt/gitlab", config_files: ["/opt/gitlab/docker-compose.yml"] }, mounts: [], backup_path: "/mnt/b", backup_path_source: "gitlab.rb", config_path: "/etc/gitlab", disk: {}, existing_backups: [], external_dependencies: [], runners_detected: [], suggested_config: { deployment: "docker-compose", compose_file: "/opt/gitlab/docker-compose.yml", compose_service: "gitlab", compose_project: "p", compose_project_directory: "/opt/gitlab", backup_path: "/mnt/b" }, incomplete: [] });
    const app = buildBody({ ...d, id: "g", name: "G", ssh: { host: "h", port: 22, username: "u", remote_tmp_dir: "/var/tmp", connect_timeout: 30 } }, { enabled: false }).config.application as Record<string, unknown>;
    expect(app).toMatchObject({ deployment: "docker-compose", compose_file: "/opt/gitlab/docker-compose.yml", compose_service: "gitlab", backup_path: "/mnt/b", container: null });
    expect(d.extra_files).toContain("/opt/gitlab/docker-compose.yml");
  });
});

let calls: { url: string; method: string; body: unknown }[] = [];
const hostSource = () => {
  const s = sourceFixture({ id: "host-1", name: "Hetzner box" }) as unknown as Source;
  (s.config.ssh as Record<string, unknown>).private_key_path = "/app/data/secrets/host-1/ssh_key";
  (s.config.ssh as Record<string, unknown>).known_hosts_path = "/app/data/secrets/host-1/known_hosts";
  return s;
};
beforeEach(() => {
  calls = [];
  setCsrfToken("csrf-1");
  vi.stubGlobal("fetch", vi.fn(async (url: string, init?: RequestInit) => {
    const method = init?.method ?? "GET";
    const body = init?.body ? JSON.parse(String(init.body)) : undefined;
    calls.push({ url, method, body });
    const json = (v: unknown, status = 200) => new Response(JSON.stringify(v), { status });
    if (url.endsWith("/sources") && method === "GET") return json([hostSource()]);
    if (url.endsWith("/sources") && method === "POST") return json({ ...sourceFixture({ id: "gitlab-prod", name: "GitLab prod" }), secrets: { private_key_present: true, known_hosts_present: true } }, 201);
    if (url.includes("/applications/discover")) return json({ id: "job-d", kind: "app_discovery", state: "QUEUED", warnings: [], resources: [], transitions: [], stage_durations: {}, result: null }, 202);
    if (url.endsWith("/jobs/job-d")) return json({ id: "job-d", kind: "app_discovery", state: "COMPLETED", warnings: [], resources: [], transitions: [], stage_durations: {}, error: null, result: { installations: [{ container: "gitlab", container_id: "abc123", image: "gitlab/gitlab-ce:17.5.2-ce.0", edition: "CE", version: "17.5.2", state: "running", health: "healthy", deployment_type: "docker", compose: null, mounts: [], backup_path: "/var/opt/gitlab/backups", backup_path_source: "default", config_path: "/etc/gitlab", disk: { free_bytes: 50e9 }, existing_backups: [], external_dependencies: [{ id: "external-redis", name: "External Redis", coverage: "not_covered", evidence: "x", note: "Redis data is never part of the GitLab backup." }], runners_detected: [], suggested_config: { deployment: "docker", container: "gitlab", backup_path: "/var/opt/gitlab/backups" }, incomplete: [] }] } });
    if (url.endsWith("/offsite/repositories")) return json([]);
    if (url.endsWith("/storage")) return json({ mode: "restic", filesystem: { total: 100e9, free: 60e9, used: 40e9 } });
    return json({});
  }));
});
afterEach(() => vi.unstubAllGlobals());

describe("GitLabWizard", () => {
  it("blocks the first step until a server is chosen, then discovers, shows dependencies and saves without any secret", async () => {
    const user = userEvent.setup();
    render(wrap(<GitLabWizard />));
    await user.type(screen.getByLabelText(/Source ID/), "gitlab-prod");
    await user.type(screen.getByLabelText(/Display name/), "GitLab prod");
    await user.click(screen.getByRole("button", { name: /^Next/ }));
    expect(await screen.findByText(/Choose a registered server or enter a new one/)).toBeInTheDocument();
    await user.selectOptions(await screen.findByLabelText(/Registered server/), "host-1");
    expect(screen.getByText(/credentials of “Hetzner box”/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^Next/ }));
    // step 2: discovery
    await user.click(await screen.findByRole("button", { name: /Discover GitLab on this server/ }));
    expect(calls.some((c) => c.url.includes("/sources/host-1/applications/discover") && c.method === "POST")).toBe(true);
    await user.click(await screen.findByRole("button", { name: /Use this installation/ }));
    await user.click(screen.getByRole("button", { name: /^Next/ }));
    // step 3: dependencies are listed with their coverage
    expect(await screen.findByText("External Redis")).toBeInTheDocument();
    expect(screen.getByText("NOT covered")).toBeInTheDocument();
    for (let i = 0; i < 4; i++) await user.click(screen.getByRole("button", { name: /^Next/ }));
    // review
    expect(screen.getByTestId("review")).toHaveTextContent("docker exec gitlab · CE 17.5.2");
    expect(screen.getByText(/1 external dependency is not covered/)).toBeInTheDocument();
    expect(screen.getByText(/No offsite repository is assigned/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /^Save$/ }));
    await waitFor(() => expect(calls.some((c) => c.url.endsWith("/sources") && c.method === "POST")).toBe(true));
    const post = calls.find((c) => c.url.endsWith("/sources") && c.method === "POST")!.body as { config: Record<string, Record<string, unknown>>; private_key?: string };
    expect(post).not.toHaveProperty("private_key");
    expect(post.config.application).toMatchObject({ type: "gitlab", container: "gitlab", deployment: "docker" });
    expect(post.config.ssh.private_key_path).toBe("/app/data/secrets/host-1/ssh_key");
    expect(JSON.stringify(post)).not.toMatch(/BEGIN [A-Z ]*PRIVATE KEY/);
  });
});

describe("Applications dashboard card", () => {
  const item = (over: Partial<AppOverviewItem> = {}): AppOverviewItem => ({
    source_id: "gitlab", name: "GitLab prod", enabled: true, provider: "gitlab", deployment: "docker", application: { provider: "gitlab", version: "17.5.2", edition: "ce" },
    consistency_class: "APPLICATION_NATIVE", verification_class: "STRUCTURE_VERIFIED", last_native_backup: { snapshot_id: "s1", at: "2026-12-18T01:00:00Z", size: 5e9 }, last_verified_backup: { snapshot_id: "s1", at: "2026-12-18T01:00:00Z", class: "STRUCTURE_VERIFIED" },
    last_restore_verified: null, last_restore_verification: null, backup_age_seconds: 40 * 3600, rpo_hours: 30, rpo_met: false, restore_readiness: "ready_with_gaps",
    missing_dependencies: [{ id: "external-redis", name: "External Redis", coverage: "not_covered", note: "never part of the backup" }], local_storage: { ok: true, free: 50e9, total: 100e9 },
    offsite: [{ repository: "R2", state: "FAILED", error: "AccessDenied" }], duration_trend: [{ job_id: "j1", at: "2026-12-17T01:00:00Z", state: "COMPLETED", duration_s: 600, retries: 0 }, { job_id: "j2", at: "2026-12-18T01:00:00Z", state: "COMPLETED", duration_s: 1200, retries: 2 }],
    retry_frequency: { runs: 10, with_retries: 3 }, active: null, next_run_at: null, ...over,
  });
  it("separates a transfer from a restorable backup and surfaces risk", () => {
    render(wrap(<AppCard a={item()} />));
    expect(screen.getAllByText("Structure verified").length).toBeGreaterThan(0);
    expect(screen.getByText(/not performed: not proven restorable/)).toBeInTheDocument();
    expect(screen.getByText("RPO exceeded")).toBeInTheDocument();
    expect(screen.getByText("Recoverable with gaps")).toBeInTheDocument();
    expect(screen.getByText(/Not covered by this backup/)).toBeInTheDocument();
    expect(screen.getByText(/Offsite replication failed separately; the local backup is intact: AccessDenied/)).toBeInTheDocument();
    expect(screen.getByText("30%")).toBeInTheDocument();
    expect(screen.queryByText("Restore verified")).toBeNull();
  });
  it("renders measured durations only", () => {
    render(<DurationTrend items={item().duration_trend} />);
    const bars = screen.getAllByRole("listitem");
    expect(bars).toHaveLength(2);
    expect(bars[1]).toHaveAttribute("title", expect.stringMatching(/2 retries/));
  });
});

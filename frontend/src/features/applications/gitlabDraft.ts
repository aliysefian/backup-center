import type { DiscoveredInstall, GitLabConfig, Source, SourceIn } from "@/api/types";

/** GitLab `SKIP=` components (core/config.py GITLAB_SKIP_TOKENS). */
export const SKIP_COMPONENTS = ["db", "uploads", "builds", "artifacts", "lfs", "terraform_state", "registry", "pages", "repositories", "packages", "ci_secure_files", "external_diffs"] as const;

const ID_RE = /^[a-z0-9][a-z0-9_-]{0,62}$/;
const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/;
const PATH_RE = /^\/[^\0\n]*$/;

export interface Draft {
  id: string;
  name: string;
  serverMode: "existing" | "new";
  hostSourceId: string;
  ssh: { host: string; port: number; username: string; remote_tmp_dir: string; connect_timeout: number; private_key_path?: string; known_hosts_path?: string };
  private_key: string;
  known_hosts: string;
  deployment: "docker" | "docker-compose";
  container: string;
  compose_file: string;
  compose_service: string;
  compose_project: string;
  compose_project_directory: string;
  backup_path: string;
  config_path: string;
  skip: string[];
  strategy: "default" | "copy";
  include_config: boolean;
  extra_files: string;
  consistency: "none" | "quiesce_workers";
  remove_remote_artifact: boolean;
  acknowledged: string[];
  times: string[];
  timezone: string;
  retention: { daily: number; weekly: number; monthly: number; yearly: number };
  rpo_hours: string;
  repositories: string[];
  enabled: boolean;
  /** what discovery found for the chosen installation (dependencies, version): informational, never sent as configuration */
  discovered: DiscoveredInstall | null;
  /** Settings of an edited source that this wizard does not expose (hooks, restore verification, timeouts, ...): carried over unchanged. */
  rawApp: Record<string, unknown>;
  rto_minutes: number | null;
}

export const emptyDraft = (): Draft => ({
  id: "", name: "", serverMode: "existing", hostSourceId: "",
  ssh: { host: "", port: 22, username: "", remote_tmp_dir: "/var/tmp", connect_timeout: 30 },
  private_key: "", known_hosts: "",
  deployment: "docker", container: "gitlab", compose_file: "", compose_service: "gitlab", compose_project: "", compose_project_directory: "",
  backup_path: "/var/opt/gitlab/backups", config_path: "/etc/gitlab", skip: [], strategy: "default", include_config: true, extra_files: "",
  consistency: "none", remove_remote_artifact: true, acknowledged: [],
  times: ["03:00"], timezone: "UTC", retention: { daily: 14, weekly: 8, monthly: 12, yearly: 2 }, rpo_hours: "", repositories: [], enabled: true, discovered: null, rawApp: {}, rto_minutes: null,
});

export function fromSource(s: Source): Draft {
  const c = s.config;
  const a = c.application as GitLabConfig;
  const d = emptyDraft();
  return {
    ...d, id: c.id, name: c.name, serverMode: "new", hostSourceId: "",
    ssh: { host: c.ssh.host, port: c.ssh.port, username: c.ssh.username, remote_tmp_dir: c.ssh.remote_tmp_dir, connect_timeout: c.ssh.connect_timeout },
    deployment: a.deployment, container: a.container ?? "", compose_file: a.compose_file ?? "", compose_service: a.compose_service ?? "", compose_project: a.compose_project ?? "",
    compose_project_directory: a.compose_project_directory ?? "", backup_path: a.backup_path, config_path: a.config_path, skip: a.skip, strategy: a.strategy, include_config: a.include_config,
    extra_files: a.extra_files.join("\n"), consistency: a.consistency, remove_remote_artifact: a.remove_remote_artifact, acknowledged: a.acknowledged_dependencies,
    times: c.schedule.times, timezone: c.schedule.timezone,
    retention: { daily: c.retention.daily, weekly: c.retention.weekly, monthly: c.retention.monthly, yearly: c.retention.yearly },
    rpo_hours: c.objectives?.rpo_hours ? String(c.objectives.rpo_hours) : "", enabled: s.enabled, rawApp: { ...(a as unknown as Record<string, unknown>) }, rto_minutes: c.objectives?.rto_minutes ?? null,
  };
}

export function applyDiscovery(d: Draft, i: DiscoveredInstall): Draft {
  const s = i.suggested_config;
  return {
    ...d, discovered: i,
    deployment: (s.deployment as Draft["deployment"]) ?? d.deployment, container: s.container ?? d.container,
    compose_file: s.compose_file ?? "", compose_service: s.compose_service ?? "", compose_project: s.compose_project ?? "", compose_project_directory: s.compose_project_directory ?? "",
    backup_path: s.backup_path ?? d.backup_path, config_path: i.config_path || d.config_path,
    extra_files: d.extra_files || (i.compose?.config_files ?? []).join("\n"),
  };
}

const lines = (t: string) => t.split("\n").map((x) => x.trim()).filter(Boolean);
const absErr = (v: string, what: string) => (!PATH_RE.test(v) || v.split("/").includes("..") ? `${what} must be an absolute path without ".."` : null);

export const STEPS = [
  { key: "server", label: "Server" },
  { key: "installation", label: "GitLab installation" },
  { key: "scope", label: "Scope & dependencies" },
  { key: "storage", label: "Storage destination" },
  { key: "schedule", label: "Schedule & retention" },
  { key: "preflight", label: "Preflight checks" },
  { key: "review", label: "Review & save" },
] as const;

export function stepErrors(step: number, d: Draft, editing: boolean): Record<string, string> {
  const e: Record<string, string> = {};
  if (step === 0) {
    if (!ID_RE.test(d.id)) e.id = "Lower-case letters, digits, - and _ (must start with a letter or digit)";
    if (!d.name.trim()) e.name = "Required";
    if (d.serverMode === "existing" && !editing && !d.hostSourceId) e.hostSourceId = "Choose a registered server or enter a new one";
    if (!d.ssh.host.trim()) e.host = "Required";
    if (!d.ssh.username.trim()) e.username = "Required";
    if (!(d.ssh.port >= 1 && d.ssh.port <= 65535)) e.port = "1-65535";
    if (d.serverMode === "new" && !editing) {
      if (!d.private_key.includes("PRIVATE KEY")) e.private_key = "A private key is required to connect";
      if (!d.known_hosts.trim()) e.known_hosts = "The trusted host key is required (strict host key checking is always on)";
    }
    const tmp = absErr(d.ssh.remote_tmp_dir, "Remote temp directory");
    if (tmp) e.remote_tmp_dir = tmp;
  }
  if (step === 1) {
    if (d.deployment === "docker") {
      if (!NAME_RE.test(d.container)) e.container = "Container name (letters, digits, _ . -)";
    } else {
      const f = absErr(d.compose_file, "Compose file");
      if (f) e.compose_file = f;
      if (!NAME_RE.test(d.compose_service)) e.compose_service = "Compose service name";
      if (d.compose_project && !NAME_RE.test(d.compose_project)) e.compose_project = "Invalid project name";
      if (d.compose_project_directory && absErr(d.compose_project_directory, "Project directory")) e.compose_project_directory = "Absolute path without \"..\"";
    }
    const b = absErr(d.backup_path, "Backup directory");
    if (b) e.backup_path = b;
    const c = absErr(d.config_path, "Configuration directory");
    if (c) e.config_path = c;
  }
  if (step === 2) {
    for (const [i, p] of lines(d.extra_files).entries()) {
      const m = absErr(p, "Path");
      if (m) e.extra_files = `Line ${i + 1}: ${m}`;
    }
  }
  if (step === 4) {
    if (d.times.length === 0 || d.times.some((t) => !/^\d{2}:\d{2}$/.test(t))) e.times = "At least one HH:MM time";
    for (const k of ["daily", "weekly", "monthly", "yearly"] as const) if (!(Number.isInteger(d.retention[k]) && d.retention[k] >= 0)) e[`retention_${k}`] = "A whole number, 0 or more";
    if (d.rpo_hours.trim() && !(Number(d.rpo_hours) >= 1)) e.rpo_hours = "Hours, at least 1";
  }
  return e;
}

export function buildBody(d: Draft, opts: { enabled: boolean; hostSource?: Source }): SourceIn {
  const ssh: Record<string, unknown> = {
    host: d.ssh.host.trim(), port: d.ssh.port, username: d.ssh.username.trim(), strict_host_key_checking: true, connect_timeout: d.ssh.connect_timeout, remote_tmp_dir: d.ssh.remote_tmp_dir.trim(),
  };
  if (opts.hostSource) {
    // reuse the credentials already stored for a registered server: the paths are server-side files, never secret contents
    ssh.private_key_path = opts.hostSource.config.ssh.private_key_path;
    ssh.known_hosts_path = opts.hostSource.config.ssh.known_hosts_path;
  }
  const app: Record<string, unknown> = {
    ...d.rawApp,
    type: "gitlab", deployment: d.deployment, backup_path: d.backup_path.trim(), config_path: d.config_path.trim(), strategy: d.strategy, skip: d.skip, include_config: d.include_config,
    extra_files: lines(d.extra_files), consistency: d.consistency, remove_remote_artifact: d.remove_remote_artifact, acknowledged_dependencies: d.acknowledged,
  };
  if (d.deployment === "docker") {
    app.container = d.container.trim();
    for (const k of ["compose_file", "compose_service", "compose_project", "compose_project_directory"]) app[k] = null;
  } else {
    app.container = null;
    app.compose_file = d.compose_file.trim();
    app.compose_service = d.compose_service.trim();
    if (d.compose_project.trim()) app.compose_project = d.compose_project.trim();
    if (d.compose_project_directory.trim()) app.compose_project_directory = d.compose_project_directory.trim();
  }
  const config: Record<string, unknown> = {
    id: d.id.trim(), name: d.name.trim(), enabled: opts.enabled, ssh, application: app,
    schedule: { enabled: true, times: [...new Set(d.times.map((t) => t.slice(0, 5)))].sort(), timezone: d.timezone, misfire_policy: "run_once" },
    retention: { ...d.retention },
    objectives: { rpo_hours: d.rpo_hours.trim() ? Number(d.rpo_hours) : null, rto_minutes: d.rto_minutes },
  };
  const body: SourceIn = { config };
  if (d.private_key.trim()) body.private_key = d.private_key.endsWith("\n") ? d.private_key : `${d.private_key}\n`;
  if (d.known_hosts.trim()) body.known_hosts = d.known_hosts.endsWith("\n") ? d.known_hosts : `${d.known_hosts}\n`;
  return body;
}

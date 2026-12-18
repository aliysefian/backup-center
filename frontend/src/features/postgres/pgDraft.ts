import type { InfraNode, InfraServer, PgDiscovery, PostgresLogicalConfig, Source, SourceIn } from "@/api/types";

const ID_RE = /^[a-z0-9][a-z0-9_-]{0,62}$/;
const NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/;
const USER_RE = /^[A-Za-z_][A-Za-z0-9_.@-]{0,63}$/;
// eslint-disable-next-line no-control-regex
const CTRL = /[\x00-\x1f\x7f]/;

export const STEPS = [
  { key: "server", label: "Server" },
  { key: "instance", label: "PostgreSQL instance" },
  { key: "credentials", label: "Credentials & discovery" },
  { key: "databases", label: "Database scope" },
  { key: "globals", label: "Global objects" },
  { key: "storage", label: "Storage destination" },
  { key: "schedule", label: "Schedule & retention" },
  { key: "verification", label: "Verification policy" },
  { key: "preflight", label: "Preflight checks" },
  { key: "review", label: "Review & save" },
] as const;

export interface PgDraft {
  id: string;
  name: string;
  serverId: string;
  deployment: "docker" | "docker-compose";
  container: string;
  compose_file: string;
  compose_service: string;
  compose_project: string;
  compose_project_directory: string;
  infra_resource_key: string;
  host: string;
  port: number;
  username: string;
  auth: "none" | "password_file" | "container_file";
  password: string;
  container_password_file: string;
  maintenance_database: string;
  databases: string[];
  exclude_databases: string[];
  auto_include_new: boolean;
  globals_enabled: boolean;
  globals_role_passwords: boolean;
  compression: number;
  verify_archives: boolean;
  times: string[];
  timezone: string;
  retention: { daily: number; weekly: number; monthly: number; yearly: number };
  rpo_hours: string;
  repositories: string[];
  confirmSchedule: boolean;
  discovery: PgDiscovery | null;
  rawApp: Record<string, unknown>;
  rto_minutes: number | null;
}

export const emptyDraft = (): PgDraft => ({
  id: "", name: "", serverId: "", deployment: "docker", container: "", compose_file: "", compose_service: "", compose_project: "", compose_project_directory: "", infra_resource_key: "",
  host: "", port: 5432, username: "", auth: "none", password: "", container_password_file: "", maintenance_database: "postgres", databases: [], exclude_databases: [], auto_include_new: false,
  globals_enabled: true, globals_role_passwords: false, compression: 6, verify_archives: true, times: ["02:30"], timezone: "UTC", retention: { daily: 7, weekly: 4, monthly: 6, yearly: 1 },
  rpo_hours: "", repositories: [], confirmSchedule: false, discovery: null, rawApp: {}, rto_minutes: null,
});

export function fromSource(s: Source): PgDraft {
  const a = s.config.application as PostgresLogicalConfig;
  const d = emptyDraft();
  return {
    ...d, id: s.config.id, name: s.config.name, serverId: "", deployment: a.deployment, container: a.container ?? "", compose_file: a.compose_file ?? "", compose_service: a.compose_service ?? "", compose_project: a.compose_project ?? "",
    compose_project_directory: a.compose_project_directory ?? "", infra_resource_key: a.infra_resource_key ?? "", host: a.host, port: a.port, username: a.username, auth: a.auth, container_password_file: a.container_password_file ?? "",
    maintenance_database: a.maintenance_database, databases: a.databases, exclude_databases: a.exclude_databases, auto_include_new: a.auto_include_new, globals_enabled: a.globals_enabled, globals_role_passwords: a.globals_role_passwords,
    compression: a.compression, verify_archives: a.verify_archives, times: s.config.schedule.times, timezone: s.config.schedule.timezone,
    retention: { daily: s.config.retention.daily, weekly: s.config.retention.weekly, monthly: s.config.retention.monthly, yearly: s.config.retention.yearly },
    rpo_hours: s.config.objectives?.rpo_hours ? String(s.config.objectives.rpo_hours) : "", confirmSchedule: s.enabled, rawApp: { ...(a as unknown as Record<string, unknown>) }, rto_minutes: s.config.objectives?.rto_minutes ?? null,
  };
}

/** Fill the instance fields from a discovered PostgreSQL instance (the Compose project's first configuration file is the compose file). */
export function applyInstance(d: PgDraft, inst: InfraNode, project?: InfraNode | null): PgDraft {
  const dock = inst.docker as { container?: string; compose?: { project?: string; service?: string } | null; hints?: Record<string, string> };
  const hints = (dock.hints ?? {}) as Record<string, string>;
  const base = { ...d, infra_resource_key: inst.key, username: d.username || hints.POSTGRES_USER || hints.PGUSER || "", name: d.name || inst.name };
  if (dock.compose?.project && project) {
    return { ...base, deployment: "docker-compose", container: "", compose_project: dock.compose.project, compose_service: dock.compose.service ?? "", compose_file: project.docker.config_files?.[0] ?? "", compose_project_directory: project.docker.working_dir ?? "" };
  }
  return { ...base, deployment: "docker", container: dock.container ?? inst.name, compose_file: "", compose_service: "", compose_project: "", compose_project_directory: "" };
}

const absErr = (v: string): boolean => !v.startsWith("/") || v.split("/").includes("..") || CTRL.test(v);

export function stepErrors(step: number, d: PgDraft, editing: boolean): Record<string, string> {
  const e: Record<string, string> = {};
  if (step === 0) {
    if (!ID_RE.test(d.id)) e.id = "Lower-case letters, digits, - and _";
    if (!d.name.trim()) e.name = "Required";
    if (!editing && !d.serverId) e.serverId = "Choose a registered server (register one on the Infrastructure page first)";
  }
  if (step === 1) {
    if (d.deployment === "docker") {
      if (!NAME_RE.test(d.container)) e.container = "Container name (letters, digits, _ . -)";
    } else {
      if (absErr(d.compose_file)) e.compose_file = "Absolute path of the compose file";
      if (!NAME_RE.test(d.compose_service)) e.compose_service = "Compose service name";
      if (d.compose_project && !NAME_RE.test(d.compose_project)) e.compose_project = "Invalid project name";
    }
  }
  if (step === 2) {
    if (!USER_RE.test(d.username)) e.username = "PostgreSQL role name";
    if (!(d.port >= 1 && d.port <= 65535)) e.port = "1-65535";
    if (d.auth === "container_file" && absErr(d.container_password_file)) e.container_password_file = "Absolute path of the Docker secret INSIDE the container";
    if (d.auth === "password_file" && !editing && !d.password) e.password = "Required for password authentication (write-only)";
    if (d.host && /\s|^-/.test(d.host)) e.host = "Invalid host";
  }
  if (step === 3) {
    if (d.databases.length === 0 && !d.auto_include_new) e.databases = "Approve at least one database (or enable automatic inclusion of new databases)";
    const bad = d.databases.find((n) => !n || n.length > 63 || CTRL.test(n));
    if (bad !== undefined) e.databases = `Invalid database name ${JSON.stringify(bad)}`;
    if (d.databases.some((n) => d.exclude_databases.includes(n))) e.databases = "A database cannot be both approved and excluded";
  }
  if (step === 6) {
    if (d.times.length === 0 || d.times.some((t) => !/^\d{2}:\d{2}$/.test(t))) e.times = "At least one HH:MM time";
    for (const k of ["daily", "weekly", "monthly", "yearly"] as const) if (!(Number.isInteger(d.retention[k]) && d.retention[k] >= 0)) e[`retention_${k}`] = "A whole number, 0 or more";
    if (d.rpo_hours.trim() && !(Number(d.rpo_hours) >= 1)) e.rpo_hours = "Hours, at least 1";
  }
  return e;
}

export function buildBody(d: PgDraft, opts: { enabled: boolean; server?: InfraServer; connection?: Source }): SourceIn {
  const ssh: Record<string, unknown> = opts.connection
    ? { host: opts.connection.config.ssh.host, port: opts.connection.config.ssh.port, username: opts.connection.config.ssh.username, strict_host_key_checking: true, connect_timeout: opts.connection.config.ssh.connect_timeout, remote_tmp_dir: opts.connection.config.ssh.remote_tmp_dir, private_key_path: opts.connection.config.ssh.private_key_path, known_hosts_path: opts.connection.config.ssh.known_hosts_path }
    : {};
  const app: Record<string, unknown> = {
    ...d.rawApp, type: "postgresql_logical", deployment: d.deployment, infra_resource_key: d.infra_resource_key || null, maintenance_database: d.maintenance_database, host: d.host.trim(), port: d.port, username: d.username.trim(),
    auth: d.auth, container_password_file: d.auth === "container_file" ? d.container_password_file.trim() : null, databases: d.databases, exclude_databases: d.exclude_databases, auto_include_new: d.auto_include_new,
    globals_enabled: d.globals_enabled, globals_role_passwords: d.globals_enabled && d.globals_role_passwords, compression: d.compression, verify_archives: d.verify_archives,
    ...(d.discovery ? { expected_extensions: Object.fromEntries(d.discovery.databases.filter((x) => d.databases.includes(x.name) && x.extensions.filter((e) => e !== "plpgsql").length).map((x) => [x.name, x.extensions.filter((e) => e !== "plpgsql")])) } : {}),
  };
  if (d.deployment === "docker") {
    app.container = d.container.trim();
    for (const k of ["compose_file", "compose_service", "compose_project", "compose_project_directory"]) app[k] = null;
  } else {
    app.container = null;
    app.compose_file = d.compose_file.trim();
    app.compose_service = d.compose_service.trim();
    app.compose_project = d.compose_project.trim() || null;
    app.compose_project_directory = d.compose_project_directory.trim() || null;
  }
  const config: Record<string, unknown> = {
    id: d.id.trim(), name: d.name.trim(), enabled: opts.enabled, ssh, application: app,
    schedule: { enabled: true, times: [...new Set(d.times.map((t) => t.slice(0, 5)))].sort(), timezone: d.timezone, misfire_policy: "run_once" },
    retention: { ...d.retention }, objectives: { rpo_hours: d.rpo_hours.trim() ? Number(d.rpo_hours) : null, rto_minutes: d.rto_minutes },
  };
  const body: SourceIn = { config };
  if (d.auth === "password_file" && d.password) body.postgres_password = d.password;
  return body;
}

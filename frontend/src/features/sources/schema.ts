import { z } from "zod";
import type { Source, SourceIn } from "@/api/types";

export const ID_RE = /^[a-z0-9][a-z0-9_-]{0,62}$/;
export const DB_NAME_RE = /^[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}$/;
export const RES_NAME_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$/;
export const USER_RE = /^[A-Za-z_][A-Za-z0-9_.@-]{0,63}$/;
export const HOST_RE = /^[A-Za-z0-9]([A-Za-z0-9.:-]{0,253}[A-Za-z0-9])?$/;
export const CONTAINER_RE = /^[A-Za-z0-9][A-Za-z0-9_.-]*$/;
const TIME_RE = /^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$/;

export function isValidTimezone(tz: string): boolean {
  try {
    new Intl.DateTimeFormat(undefined, { timeZone: tz });
    return true;
  } catch {
    return false;
  }
}

export function listTimezones(): string[] {
  const f = (Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf;
  const base = f ? f("timeZone") : ["Asia/Tehran", "Europe/London", "America/New_York"];
  return base.includes("UTC") ? base : ["UTC", ...base];
}

/** Returns an error message or null. Mirrors core/config.py _abs_path + DirectoryConfig._p */
export function remotePathError(v: string): string | null {
  if (!v.startsWith("/") || v.includes("\0") || v.includes("\n")) return "Must be an absolute path";
  if (v.split("/").includes("..")) return "Must not contain '..'";
  if (v.replace(/\/+$/, "") === "") return "Refusing to back up the filesystem root";
  return null;
}

const int = (min: number, max?: number, label = "Value") => {
  let s = z.number({ invalid_type_error: `${label} must be a number` }).int(`${label} must be a whole number`).min(min, `${label} must be at least ${min}`);
  if (max !== undefined) s = s.max(max, `${label} must be at most ${max}`);
  return s;
};

export const dbSchema = z.object({
  name: z.string().trim().regex(DB_NAME_RE, "Invalid database name"),
  enabled: z.boolean(),
  required: z.boolean(),
  required_tables: z.string(),
  _extra: z.record(z.unknown()).optional(),
});
export const dirSchema = z.object({
  name: z.string().trim().regex(RES_NAME_RE, "Use letters, digits, '_', '.', '-'").refine((v) => v !== "databases" && v !== "docker", "'databases' and 'docker' are reserved"),
  remote_path: z.string().trim().superRefine((v, ctx) => {
    const e = remotePathError(v);
    if (e) ctx.addIssue({ code: "custom", message: e });
  }),
  required: z.boolean(),
  incremental: z.boolean(),
  excludes: z.string(),
  symlinks: z.enum(["skip", "preserve_safe", "copy_safe"]),
  bandwidth_limit_kbps: z.string().trim().refine((v) => v === "" || (/^\d+$/.test(v) && Number(v) >= 1), "Empty or a positive whole number"),
  exp_min_files: z.string().trim().regex(/^\d*$/, "Empty or a whole number"),
  exp_min_bytes: z.string().trim().regex(/^\d*$/, "Empty or a whole number"),
  exp_max_shrink_percent: z.string().trim().refine((v) => v === "" || (/^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 100), "Empty or 1-100"),
  exp_required_paths: z.string().refine((v) => v.split("\n").every((l) => !l.trim() || !l.split("/").includes("..")), "Paths must not contain '..'"),
  exp_allow_empty: z.boolean(),
  exp_action: z.enum(["warn", "fail"]),
  _extra: z.record(z.unknown()).optional(),
});

const base = z.object({
  id: z.string().trim().regex(ID_RE, "Lowercase letters, digits, '-' and '_' (max 63), starting with a letter or digit"),
  name: z.string().trim().min(1, "Name is required").max(120),
  ssh: z.object({
    host: z.string().trim().refine((v) => HOST_RE.test(v) && !v.startsWith("-"), "Invalid host name or address"),
    port: int(1, 65535, "Port"),
    username: z.string().trim().regex(USER_RE, "Invalid SSH username"),
    connect_timeout: int(1, 600, "Timeout"),
    remote_tmp_dir: z.string().trim().refine((v) => remotePathError(v === "/" ? "/x" : v) === null, "Must be an absolute path without '..'"),
  }),
  private_key: z.string(),
  known_hosts: z.string(),
  postgres_password: z.string(),
  pgEnabled: z.boolean(),
  pg: z.object({
    mode: z.enum(["host", "docker", "tunnel"]),
    host: z.string().trim(),
    port: int(1, 65535, "Port"),
    username: z.string().trim(),
    backup_globals: z.boolean(),
    compression: int(0, 9, "Compression"),
    docker_container: z.string().trim(),
    databases: z.array(dbSchema),
    _extra: z.record(z.unknown()).optional(),
  }),
  directories: z.array(dirSchema),
  dockerEnabled: z.boolean(),
  docker: z.object({
    containers: z.string(),
    volumes: z.string(),
    include_volumes: z.boolean(),
    include_bind_mounts: z.boolean(),
    include_config: z.boolean(),
    compose_files: z.string(),
    exclude_bind_paths: z.string(),
    helper_image: z.string().trim().regex(/^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,200}$/, "Invalid image reference"),
    consistency: z.enum(["none", "pause", "stop"]),
    _extra: z.record(z.unknown()).optional(),
  }),
  schedule: z.object({
    enabled: z.boolean(),
    times: z.array(z.string().trim().regex(TIME_RE, "Use HH:MM (24h)")).min(1, "Add at least one time").max(24, "At most 24 times per day")
      .refine((t) => new Set(t.map((x) => x.slice(0, 5))).size === t.length, "Duplicate time"),
    timezone: z.string().trim().refine(isValidTimezone, "Unknown IANA timezone"),
    misfire_policy: z.enum(["run_once", "skip"]),
  }),
  verification: z.object({
    verify_file_count: z.boolean(),
    verify_file_size: z.boolean(),
    verify_archives: z.boolean(),
    database_restore_test: z.boolean(),
    max_unstable_retries: int(0, 10, "Retries"),
    fail_on_unstable: z.boolean(),
  }),
  objectives: z.object({
    rpo_hours: z.string().trim().refine((v) => v === "" || (/^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 8760), "Empty or 1-8760"),
    rto_minutes: z.string().trim().refine((v) => v === "" || (/^\d+$/.test(v) && Number(v) >= 1 && Number(v) <= 43200), "Empty or 1-43200"),
  }),
  retention: z.object({ hourly: int(0, 744, "Hourly"), daily: int(0, undefined, "Daily"), weekly: int(0, undefined, "Weekly"), monthly: int(0, undefined, "Monthly"), yearly: int(0, undefined, "Yearly") }),
  consistency: z.object({
    mode: z.enum(["best_effort", "write_freeze", "filesystem_snapshot"]),
    freeze_command: z.string(),
    unfreeze_command: z.string(),
    snapshot_command: z.string(),
    snapshot_release_command: z.string(),
  }),
  saveDisabled: z.boolean(),
});

export type SourceFormValues = z.infer<typeof base>;

const argv = (s: string) => s.split("\n").map((x) => x.trim()).filter(Boolean);
const lines = argv;

export function makeSourceSchema(editing: boolean) {
  return base.superRefine((v, ctx) => {
    const add = (path: (string | number)[], message: string) => ctx.addIssue({ code: "custom", path, message });
    if (!editing) {
      if (!v.private_key.trim()) add(["private_key"], "A private key is required to connect");
      if (!v.known_hosts.trim()) add(["known_hosts"], "Host key is required (strict host key checking is always on)");
    }
    const dbs = v.pgEnabled ? v.pg.databases : [];
    if (v.pgEnabled) {
      if (!HOST_RE.test(v.pg.host) || v.pg.host.startsWith("-")) add(["pg", "host"], "Invalid host");
      if (!USER_RE.test(v.pg.username)) add(["pg", "username"], "Invalid PostgreSQL username");
      if (v.pg.mode === "docker" && !v.pg.docker_container) add(["pg", "docker_container"], "Container name is required for docker mode");
      if (v.pg.docker_container && !CONTAINER_RE.test(v.pg.docker_container)) add(["pg", "docker_container"], "Invalid container name");
      const seen = new Set<string>();
      v.pg.databases.forEach((d, i) => {
        if (seen.has(d.name)) add(["pg", "databases", i, "name"], "Duplicate database name");
        seen.add(d.name);
      });
    }
    const seen = new Set<string>();
    v.directories.forEach((d, i) => {
      if (seen.has(d.name)) add(["directories", i, "name"], "Duplicate directory name");
      seen.add(d.name);
    });
    if (v.dockerEnabled) {
      const d = v.docker;
      const names = [...lines(d.containers), ...lines(d.volumes)];
      names.forEach((n) => {
        if (!RES_NAME_RE.test(n)) add(["docker", "containers"], `Invalid docker name: ${n}`);
      });
      [...lines(d.compose_files), ...lines(d.exclude_bind_paths)].forEach((p) => {
        if (!p.startsWith("/") || p.split("/").includes("..")) add(["docker", "compose_files"], `Must be an absolute path: ${p}`);
      });
      if (!names.length && !lines(d.compose_files).length) add(["docker", "containers"], "Select at least one container, volume or compose file");
      if (d.consistency !== "none" && !lines(d.containers).length) add(["docker", "consistency"], "Pause/stop needs at least one container");
    }
    if (dbs.length === 0 && v.directories.length === 0 && !v.dockerEnabled) add(["directories"], "A source needs at least one database, directory or Docker section");
    if (v.consistency.mode === "write_freeze" && !(argv(v.consistency.freeze_command).length && argv(v.consistency.unfreeze_command).length)) {
      add(["consistency", "freeze_command"], "write_freeze requires freeze and unfreeze commands");
    }
    if (v.consistency.mode === "filesystem_snapshot" && !argv(v.consistency.snapshot_command).length) add(["consistency", "snapshot_command"], "filesystem_snapshot requires a snapshot command");
    for (const k of ["freeze_command", "unfreeze_command", "snapshot_command", "snapshot_release_command"] as const) {
      const a = argv(v.consistency[k]);
      if (a.length && !a[0].startsWith("/")) add(["consistency", k], "The executable must be an absolute path");
    }
  });
}
export const sourceSchema = makeSourceSchema(false);

export const defaultValues: SourceFormValues = {
  id: "",
  name: "",
  ssh: { host: "", port: 22, username: "", connect_timeout: 30, remote_tmp_dir: "/var/tmp" },
  private_key: "",
  known_hosts: "",
  postgres_password: "",
  pgEnabled: false,
  pg: { mode: "host", host: "localhost", port: 5432, username: "", backup_globals: true, compression: 6, docker_container: "", databases: [], _extra: {} },
  directories: [],
  dockerEnabled: false,
  docker: { containers: "", volumes: "", include_volumes: true, include_bind_mounts: true, include_config: true, compose_files: "", exclude_bind_paths: "", helper_image: "alpine", consistency: "none", _extra: {} },
  schedule: { enabled: true, times: ["03:00"], timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || "UTC", misfire_policy: "run_once" },
  verification: { verify_file_count: true, verify_file_size: true, verify_archives: true, database_restore_test: true, max_unstable_retries: 2, fail_on_unstable: false },
  objectives: { rpo_hours: "", rto_minutes: "" },
  retention: { hourly: 0, daily: 14, weekly: 8, monthly: 12, yearly: 2 },
  consistency: { mode: "best_effort", freeze_command: "", unfreeze_command: "", snapshot_command: "", snapshot_release_command: "" },
  saveDisabled: true,
};

export const newDatabase = () => ({ name: "", enabled: true, required: true, required_tables: "", _extra: {} as Record<string, unknown> });
export const newDirectory = () => ({ name: "", remote_path: "", required: true, incremental: true, excludes: "", symlinks: "skip" as const, bandwidth_limit_kbps: "", exp_min_files: "", exp_min_bytes: "", exp_max_shrink_percent: "", exp_required_paths: "", exp_allow_empty: false, exp_action: "warn" as const, _extra: {} as Record<string, unknown> });

const omit = <T extends object>(o: T, keys: string[]) => Object.fromEntries(Object.entries(o).filter(([k]) => !keys.includes(k))) as Record<string, unknown>;

/** Map a stored source into form values. Secrets are never populated; unknown stored fields are kept in _extra. */
export function fromSource(s: Source): SourceFormValues {
  const c = s.config;
  const pg = c.postgresql;
  return {
    ...defaultValues,
    id: c.id,
    name: c.name,
    ssh: { host: c.ssh.host, port: c.ssh.port, username: c.ssh.username, connect_timeout: c.ssh.connect_timeout, remote_tmp_dir: c.ssh.remote_tmp_dir },
    pgEnabled: !!pg,
    pg: pg
      ? {
          mode: pg.mode, host: pg.host, port: pg.port, username: pg.username, backup_globals: pg.backup_globals, compression: pg.compression, docker_container: pg.docker_container ?? "",
          databases: pg.databases.map((d) => ({ name: d.name, enabled: d.enabled, required: d.required, required_tables: (d.required_tables ?? []).join("\n"), _extra: omit(d, ["name", "enabled", "required", "required_tables"]) })),
          _extra: omit(pg, ["mode", "host", "port", "username", "backup_globals", "compression", "docker_container", "databases", "password_file"]),
        }
      : defaultValues.pg,
    directories: c.directories.map((d) => ({
      name: d.name, remote_path: d.remote_path, required: d.required, incremental: d.incremental, excludes: d.excludes.join("\n"), symlinks: d.symlinks,
      bandwidth_limit_kbps: d.bandwidth_limit_kbps ? String(d.bandwidth_limit_kbps) : "",
      exp_min_files: d.expectations?.min_files != null ? String(d.expectations.min_files) : "", exp_min_bytes: d.expectations?.min_bytes != null ? String(d.expectations.min_bytes) : "",
      exp_max_shrink_percent: d.expectations?.max_shrink_percent != null ? String(d.expectations.max_shrink_percent) : "", exp_required_paths: (d.expectations?.required_paths ?? []).join("\n"),
      exp_allow_empty: d.expectations?.allow_empty ?? false, exp_action: d.expectations?.action ?? "warn",
      _extra: omit(d, ["name", "remote_path", "required", "incremental", "excludes", "symlinks", "bandwidth_limit_kbps", "expectations"]),
    })),
    dockerEnabled: !!c.docker,
    docker: c.docker
      ? {
          containers: c.docker.containers.join("\n"), volumes: c.docker.volumes.join("\n"), include_volumes: c.docker.include_volumes, include_bind_mounts: c.docker.include_bind_mounts,
          include_config: c.docker.include_config, compose_files: c.docker.compose_files.join("\n"), exclude_bind_paths: c.docker.exclude_bind_paths.join("\n"),
          helper_image: c.docker.helper_image, consistency: c.docker.consistency,
          _extra: omit(c.docker, ["containers", "volumes", "include_volumes", "include_bind_mounts", "include_config", "compose_files", "exclude_bind_paths", "helper_image", "consistency"]),
        }
      : defaultValues.docker,
    schedule: { ...c.schedule },
    verification: {
      verify_file_count: c.verification.verify_file_count, verify_file_size: c.verification.verify_file_size, verify_archives: c.verification.verify_archives,
      database_restore_test: c.verification.database_restore_test, max_unstable_retries: c.verification.max_unstable_retries, fail_on_unstable: c.verification.fail_on_unstable,
    },
    objectives: { rpo_hours: c.objectives?.rpo_hours != null ? String(c.objectives.rpo_hours) : "", rto_minutes: c.objectives?.rto_minutes != null ? String(c.objectives.rto_minutes) : "" },
    retention: { hourly: 0, ...c.retention },
    consistency: {
      mode: c.consistency.mode, freeze_command: c.consistency.freeze_command.join("\n"), unfreeze_command: c.consistency.unfreeze_command.join("\n"),
      snapshot_command: c.consistency.snapshot_command.join("\n"), snapshot_release_command: c.consistency.snapshot_release_command.join("\n"),
    },
    saveDisabled: !s.enabled,
  };
}

/** Keys that must never be sent in config for API-managed sources. */
export const FORBIDDEN_CONFIG_KEYS = ["private_key_path", "known_hosts_path", "password_file"];

/** Build the SourceIn request body. `enabled` is explicit so a source can be saved disabled until tested. */
export function buildSourceIn(v: SourceFormValues, opts: { enabled: boolean }): SourceIn {
  const dbs = v.pg.databases.map((d) => ({
    ...(d._extra ?? {}), name: d.name.trim(), enabled: d.enabled, required: d.required, required_tables: lines(d.required_tables),
  }));
  const config: Record<string, unknown> = {
    id: v.id.trim(),
    name: v.name.trim(),
    enabled: opts.enabled,
    ssh: { host: v.ssh.host.trim(), port: v.ssh.port, username: v.ssh.username.trim(), strict_host_key_checking: true, connect_timeout: v.ssh.connect_timeout, remote_tmp_dir: v.ssh.remote_tmp_dir.trim() },
    directories: v.directories.map((d) => ({
      ...(d._extra ?? {}), name: d.name.trim(), remote_path: d.remote_path.trim(), required: d.required, incremental: d.incremental, excludes: lines(d.excludes), symlinks: d.symlinks,
      bandwidth_limit_kbps: d.bandwidth_limit_kbps.trim() ? Number(d.bandwidth_limit_kbps) : null,
      expectations: {
        min_files: d.exp_min_files.trim() ? Number(d.exp_min_files) : null, min_bytes: d.exp_min_bytes.trim() ? Number(d.exp_min_bytes) : null,
        max_shrink_percent: d.exp_max_shrink_percent.trim() ? Number(d.exp_max_shrink_percent) : null, required_paths: lines(d.exp_required_paths),
        allow_empty: d.exp_allow_empty, action: d.exp_action,
      },
    })),
    schedule: { ...v.schedule, times: [...new Set(v.schedule.times.map((t) => t.trim().slice(0, 5)))].sort(), timezone: v.schedule.timezone.trim() },
    verification: { checksum: "sha256", ...v.verification },
    objectives: { rpo_hours: v.objectives.rpo_hours.trim() ? Number(v.objectives.rpo_hours) : null, rto_minutes: v.objectives.rto_minutes.trim() ? Number(v.objectives.rto_minutes) : null },
    retention: { ...v.retention },
    consistency: {
      mode: v.consistency.mode, freeze_command: argv(v.consistency.freeze_command), unfreeze_command: argv(v.consistency.unfreeze_command),
      snapshot_command: argv(v.consistency.snapshot_command), snapshot_release_command: argv(v.consistency.snapshot_release_command),
    },
  };
  if (v.pgEnabled) {
    config.postgresql = {
      ...(v.pg._extra ?? {}), mode: v.pg.mode, host: v.pg.host.trim(), port: v.pg.port, username: v.pg.username.trim(), backup_globals: v.pg.backup_globals,
      compression: v.pg.compression, docker_container: v.pg.mode === "docker" ? v.pg.docker_container.trim() : v.pg.docker_container.trim() || null, databases: dbs,
    };
  }
  if (v.dockerEnabled) {
    const d = v.docker;
    config.docker = {
      ...(d._extra ?? {}), containers: lines(d.containers), volumes: lines(d.volumes), include_volumes: d.include_volumes, include_bind_mounts: d.include_bind_mounts,
      include_config: d.include_config, compose_files: lines(d.compose_files), exclude_bind_paths: lines(d.exclude_bind_paths), helper_image: d.helper_image.trim(), consistency: d.consistency,
    };
  }
  const body: SourceIn = { config };
  if (v.private_key.trim()) body.private_key = v.private_key.endsWith("\n") ? v.private_key : `${v.private_key}\n`;
  if (v.known_hosts.trim()) body.known_hosts = v.known_hosts.endsWith("\n") ? v.known_hosts : `${v.known_hosts}\n`;
  if (v.pgEnabled && v.postgres_password) body.postgres_password = v.postgres_password;
  return body;
}

export const STEPS = [
  { key: "connection", label: "Server Connection", fields: ["id", "name", "ssh", "private_key", "known_hosts"] },
  { key: "databases", label: "Databases", fields: ["pgEnabled", "pg", "postgres_password"] },
  { key: "directories", label: "Directories & Docker", fields: ["directories", "dockerEnabled", "docker"] },
  { key: "schedule", label: "Schedule", fields: ["schedule", "objectives"] },
  { key: "storage", label: "Storage & Verification", fields: ["verification", "retention", "consistency"] },
  { key: "review", label: "Review & Test", fields: [] },
] as const;

/** Step index that owns a form field path (e.g. "pg.databases.0.name" -> 1). */
export function stepOfField(path: string): number {
  const root = path.split(".")[0];
  const i = STEPS.findIndex((s) => (s.fields as readonly string[]).includes(root));
  return i < 0 ? 0 : i;
}

/** Map backend validation locations (postgresql.*) to form field names. */
export function backendPathToField(p: string): string {
  return p.replace(/^postgresql(\.|$)/, "pg$1").replace(/\.private_key_path|\.known_hosts_path/, "");
}

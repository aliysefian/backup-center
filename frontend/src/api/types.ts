export type Role = "viewer" | "operator" | "admin";

export interface User {
  id: string;
  username: string;
  role: Role;
  active: boolean;
  must_change_password: boolean;
  last_login_at: string | null;
}
export interface Me {
  user: User;
  csrf_token: string;
}

export interface Page<T> {
  items: T[];
  total: number;
  page: number;
  page_size: number;
}

export type VerifyStatus = "passed" | "failed" | "pending" | "not_tested" | "not_applicable" | "warning";

export const ACTIVE_STATES = [
  "QUEUED",
  "PREFLIGHT",
  "SOURCE_PREPARATION",
  "DATABASE_BACKUP",
  "FILE_TRANSFER",
  "CHECKSUM_VERIFICATION",
  "ARCHIVE_VERIFICATION",
  "RESTORE_TEST",
  "REPOSITORY_COMMIT",
  "RETRYING",
] as const;
export const PIPELINE = ACTIVE_STATES.slice(0, 9);
export const TERMINAL_STATES = ["COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED", "CANCELLED", "QUARANTINED"] as const;
export const ALL_STATES = [...ACTIVE_STATES, ...TERMINAL_STATES, "INTERRUPTED"] as const;
export type JobState = (typeof ALL_STATES)[number];

export interface ApiErrorPayload {
  code: string;
  message: string;
  correlation_id: string | null;
  details?: unknown;
}

export interface Resource {
  kind: string;
  name: string;
  required: boolean;
  status: string;
  bytes_done: number;
  bytes_total: number | null;
  files_total: number | null;
  transfer: VerifyStatus;
  sha256: VerifyStatus;
  archive: VerifyStatus;
  restore: VerifyStatus;
  application: VerifyStatus;
  details: Record<string, unknown>;
}

export interface Job {
  id: string;
  kind: string;
  source_id: string;
  trigger: string;
  state: JobState;
  created_at: string;
  started_at: string | null;
  finished_at: string | null;
  attempt: number;
  retry_count: number;
  bytes_done: number;
  bytes_total: number | null;
  speed_bps: number | null;
  size_bytes: number | null;
  integrity_status: VerifyStatus;
  restore_status: VerifyStatus;
  snapshot_id: string | null;
  error: Record<string, unknown> | null;
  warnings: string[];
  cancel_requested: boolean;
  requested_by: string | null;
  deferral_reason?: string | null;
  deferred_until?: string | null;
}

export interface JobDetail extends Job {
  config_revision: number;
  params: Record<string, unknown>;
  stage_durations: Record<string, number>;
  result: { checks?: ConnectionCheck[]; ok?: boolean; [k: string]: unknown } | null;
  report_path: string | null;
  available_at: string;
  resources: Resource[];
  transitions: { from: string | null; to: string; at: string; note: string | null }[];
  elapsed_seconds: number | null;
  eta_seconds: number | null;
}

export interface ConnectionCheck {
  name: string;
  ok: boolean;
  detail: string;
  severity: string;
}

export interface Snapshot {
  id: string;
  source_id: string;
  job_id: string;
  created_at: string;
  storage_mode: string;
  restic_snapshot_id: string | null;
  verified_path: string;
  logical_size: number;
  file_count: number;
  pinned: boolean;
  status: string;
  consistency_mode: string;
  verification: Record<string, unknown> & {
    transfer_complete?: boolean;
    checksum_passed?: boolean;
    archive_valid?: boolean;
    restore_test_passed?: boolean;
    restore_test_status?: VerifyStatus;
  };
  /** Added by migration 0008. Older snapshots are UNKNOWN / NOT_VERIFIED and are never upgraded retroactively. */
  consistency_class?: ConsistencyClass;
  verification_class?: VerificationClass;
  application?: { provider?: string; name?: string; version?: string | null; edition?: string | null; backup_version?: string | null; deployment_type?: string } | null;
}

export type ConsistencyClass = "UNKNOWN" | "LIVE_FILE_COPY" | "CRASH_CONSISTENT" | "APPLICATION_NATIVE" | "APPLICATION_QUIESCED" | "DATABASE_LOGICAL";
export type VerificationClass = "NOT_VERIFIED" | "CHECKSUM_VERIFIED" | "STRUCTURE_VERIFIED" | "RESTORE_VERIFIED" | "VERIFICATION_FAILED";

/* ------------------------------------------------------------------ source config */
export interface DatabaseConfig {
  name: string;
  enabled: boolean;
  required: boolean;
  required_schemas: string[];
  required_tables: string[];
  required_extensions: string[];
  min_row_counts: Record<string, number>;
  queries: unknown[];
  media_references: unknown[];
}
export interface PostgresConfig {
  mode: "host" | "docker" | "tunnel";
  host: string;
  port: number;
  username: string;
  password_file?: string | null;
  format?: "custom";
  compression: number;
  backup_globals: boolean;
  globals_role_passwords: boolean;
  docker_container: string | null;
  sequential: boolean;
  nice: number;
  databases: DatabaseConfig[];
}
export interface DockerConfig {
  containers: string[];
  volumes: string[];
  include_volumes: boolean;
  include_bind_mounts: boolean;
  include_config: boolean;
  compose_files: string[];
  exclude_bind_paths: string[];
  helper_image: string;
  consistency: "none" | "pause" | "stop";
  volume_timeout_seconds: number;
}
export interface DirectoryConfig {
  name: string;
  remote_path: string;
  required: boolean;
  incremental: boolean;
  excludes: string[];
  symlinks: "skip" | "preserve_safe" | "copy_safe";
  bandwidth_limit_kbps: number | null;
  timeout_seconds: number;
  verify_archives: boolean;
  expectations?: ExpectationsConfig;
}
export interface ExpectationsConfig {
  min_files: number | null;
  min_bytes: number | null;
  required_paths: string[];
  max_shrink_percent: number | null;
  allow_empty: boolean;
  action: "warn" | "fail";
}
export interface ScheduleConfig {
  enabled: boolean;
  times: string[];
  timezone: string;
  misfire_policy: "run_once" | "skip";
}
export interface VerificationConfig {
  checksum: "sha256";
  verify_file_count: boolean;
  verify_file_size: boolean;
  verify_archives: boolean;
  database_restore_test: boolean;
  max_unstable_retries: number;
  fail_on_unstable: boolean;
}
export interface RetentionConfig {
  hourly?: number;
  daily: number;
  weekly: number;
  monthly: number;
  yearly: number;
}
export interface ConsistencyConfig {
  mode: "best_effort" | "write_freeze" | "filesystem_snapshot";
  freeze_command: string[];
  unfreeze_command: string[];
  snapshot_command: string[];
  snapshot_release_command: string[];
}
export interface HookConfig {
  name: string;
  argv: string[];
  timeout_seconds: number;
  on_failure: "fail" | "warn";
}
export interface RestoreVerificationConfig {
  host_source: string;
  work_dir: string;
  image: string | null;
  pull_image: boolean;
  memory: string;
  cpus: number;
  startup_timeout_seconds: number;
  restore_timeout_seconds: number;
  min_free_gb: number;
  sample_projects: number;
}
export interface GitLabConfig {
  type: "gitlab";
  deployment: "docker" | "docker-compose";
  container: string | null;
  compose_file: string | null;
  compose_project_directory: string | null;
  compose_project: string | null;
  compose_service: string | null;
  backup_path: string;
  config_path: string;
  strategy: "default" | "copy";
  skip: string[];
  extra_files: string[];
  include_config: boolean;
  consistency: "none" | "quiesce_workers";
  remove_remote_artifact: boolean;
  backup_timeout_seconds: number;
  transfer_timeout_seconds: number;
  stage_retry_attempts: number;
  stage_retry_base_seconds: number;
  acknowledged_dependencies: string[];
  hooks: Record<string, HookConfig[]>;
  restore_verification: RestoreVerificationConfig | null;
  capture_inventory: boolean;
}
export interface PostgresLogicalConfig {
  type: "postgresql_logical";
  deployment: "docker" | "docker-compose";
  container: string | null;
  compose_file: string | null;
  compose_project_directory: string | null;
  compose_project: string | null;
  compose_service: string | null;
  infra_resource_key: string | null;
  maintenance_database: string;
  host: string;
  port: number;
  username: string;
  auth: "none" | "password_file" | "container_file";
  container_password_file: string | null;
  databases: string[];
  exclude_databases: string[];
  auto_include_new: boolean;
  compression: number;
  globals_enabled: boolean;
  globals_role_passwords: boolean;
  nice: number;
  instance_slots: number;
  lock_wait_timeout_seconds: number;
  verify_archives: boolean;
  expected_extensions: Record<string, string[]>;
  backup_timeout_seconds: number;
  transfer_timeout_seconds: number;
  stage_retry_attempts: number;
  stage_retry_base_seconds: number;
  hooks: Record<string, HookConfig[]>;
  acknowledged_dependencies: string[];
  remove_remote_artifact: boolean;
}
export interface ComposeConfigApp {
  type: "compose_config";
  project: string;
  infra_resource_key: string | null;
  config_files: string[];
  env_files: string[];
  extra_files: string[];
  include_metadata: boolean;
  hooks: Record<string, HookConfig[]>;
  acknowledged_dependencies: string[];
  backup_timeout_seconds: number;
  transfer_timeout_seconds: number;
  stage_retry_attempts: number;
  stage_retry_base_seconds: number;
  remove_remote_artifact: boolean;
}
export interface ExportImportApp {
  type: "export_import";
  export_source_id: string | null;
  export_provider: "postgresql_logical" | "gitlab" | "files" | null;
  server_id: string | null;
  expected_interval_hours: number;
  discovery_interval_minutes: number;
  import_policy: "all_missing" | "latest_only";
}
export type ApplicationConfig = GitLabConfig | PostgresLogicalConfig | ComposeConfigApp | ExportImportApp;
export interface SourceConfig {
  id: string;
  name: string;
  enabled: boolean;
  ssh: {
    host: string;
    port: number;
    username: string;
    private_key_path?: string;
    known_hosts_path?: string;
    strict_host_key_checking: boolean;
    connect_timeout: number;
    remote_tmp_dir: string;
    mode?: "ssh" | "read_only_export";
  };
  postgresql: PostgresConfig | null;
  directories: DirectoryConfig[];
  docker?: DockerConfig | null;
  application?: ApplicationConfig | null;
  schedule: ScheduleConfig;
  verification: VerificationConfig;
  retention: RetentionConfig;
  consistency: ConsistencyConfig;
  objectives?: { rpo_hours: number | null; rto_minutes: number | null };
}

export interface Source {
  id: string;
  name: string;
  enabled: boolean;
  revision: number;
  config: SourceConfig;
  health: string;
  health_detail: { checks?: ConnectionCheck[] } | null;
  health_checked_at: string | null;
  next_run_at: string | null;
  last_verified_at: string | null;
  secrets: { private_key_present?: boolean; known_hosts_present?: boolean; postgres_password_present?: boolean };
}

export interface SourceIn {
  config: Record<string, unknown>;
  private_key?: string | null;
  known_hosts?: string | null;
  postgres_password?: string | null;
}

export interface HostKey {
  known_hosts_line: string;
  fingerprint: string;
  type: string;
  bits?: number | null;
}

/* ------------------------------------------------------------------ dashboard */
export type Protection = "protected" | "unproven" | "at_risk" | "unprotected";
export interface DashboardSource {
  id: string;
  name: string;
  read_only_export?: boolean;
  protection: Protection;
  last_verified_at: string | null;
  last_verified_age_seconds: number | null;
  last_snapshot_id: string | null;
  restore_test_status: VerifyStatus;
  next_run_at: string | null;
  health: string;
  failing: boolean;
  last_failure: { job_id: string; at: string | null; error: Record<string, unknown> | null } | null;
  resources: { databases: number; directories: number };
  objectives: { rpo_hours: number; rpo_met: boolean; rto_minutes: number | null; observed_rto_seconds: number | null; rto_met: boolean | null };
  setup_issues?: string[];
  last_snapshot: { file_count: number; logical_size: number; storage_mode: string } | null;
  last_drill: { status: string; at: string | null; duration_seconds: number | null } | null;
}
export interface Alert {
  key: string;
  title: string;
  severity: string;
  since: string | null;
}
export interface Dashboard {
  sources: DashboardSource[];
  active_jobs: Job[];
  recent_failures: Job[];
  storage: { total: number | null; free: number | null; used: number | null; ok: boolean };
  storage_mode: string;
  host_backup_root: string;
  calendar: Record<string, Record<string, number>>;
  alerts: Alert[];
  heartbeats: { worker_age_seconds: number | null; scheduler_age_seconds: number | null };
}

/* ------------------------------------------------------------------ integrity */
export interface MatrixRow {
  kind: string;
  name: string;
  required: boolean;
  transfer: VerifyStatus;
  sha256: VerifyStatus;
  archive: VerifyStatus;
  restore: VerifyStatus;
  application: VerifyStatus;
  details: Record<string, unknown>;
}
export interface VerificationRecord {
  id: string | number;
  kind: string;
  level: string | null;
  status: VerifyStatus | string;
  snapshot_id: string | null;
  started_at: string | null;
  finished_at: string | null;
  details: Record<string, unknown> | null;
}
export interface IntegritySource {
  source_id: string;
  source_name: string;
  job_id: string | null;
  snapshot_id: string | null;
  checked_at: string | null;
  matrix: MatrixRow[];
  verifications: VerificationRecord[];
}
export interface Integrity {
  sources: IntegritySource[];
  legend: string[];
}

/* ------------------------------------------------------------------ recovery */
export interface RecoveryRequest {
  id: string;
  snapshot_id: string;
  source_id: string;
  resources: string[];
  mode: string;
  destination: string | null;
  status: string;
  requested_by: string | null;
  created_at: string;
  finished_at: string | null;
  job_id: string | null;
  report: Record<string, unknown> | null;
}
export interface RecoveryValidation {
  ok: boolean;
  issues: string[];
  files: number;
  bytes: number;
  free_bytes: number;
  destination: string;
}

/* ------------------------------------------------------------------ storage */
export interface Storage {
  mode: string;
  host_backup_root: string;
  container_paths: Record<string, string>;
  mount_ok: boolean;
  mount_error: string | null;
  filesystem: { total: number; free: number; used: number } | null;
  logical_backup_bytes: number;
  repository_bytes: number | null;
  verified_dir_bytes: number | null;
  quarantine_bytes: number | null;
  staging_bytes: number | null;
  recovery_bytes: number | null;
  deduplication: { ratio: number | null; logical_bytes: number; physical_bytes: number | null; note: string };
  growth: { date: string; logical_bytes: number }[];
  retention: Record<string, RetentionConfig>;
  maintenance: Record<string, { last_check: string | null; last_check_level: string | null; last_check_status: string | null }>;
  alerts: string[];
  marker: string;
}
export interface RetentionPreview {
  source_id: string;
  policy: RetentionConfig;
  blocked: boolean;
  blocked_reason: string | null;
  keep: { id: string; created_at: string; reasons: string[]; offsite?: string[] }[];
  remove: { id: string; created_at: string; logical_size: number; offsite?: string[]; only_copy?: boolean }[];
  warnings?: string[];
  suspect_snapshots?: string[];
  reclaim_logical_bytes: number;
  reclaim_physical_estimate_bytes: number | null;
  note: string;
}

/* ------------------------------------------------------------------ misc */
export interface ScheduleRow {
  source_id: string;
  name: string;
  enabled: boolean;
  schedule: ScheduleConfig;
  next_run_at: string | null;
  last_scheduled_at: string | null;
}
export interface NotificationPolicy {
  events: Record<string, boolean>;
  dedup_window_minutes: number;
  quiet_hours?: { enabled: boolean; start: string; end: string; timezone: string };
  escalate_after_minutes?: number;
  providers: {
    email: { enabled: boolean; host: string; port: number; starttls: boolean; username: string; password_file: string; from: string; to: string[] };
    telegram: { enabled: boolean; bot_token_file: string; chat_id: string };
    webhook: { enabled: boolean; url: string; secret_file: string };
  };
  events_catalog: Record<string, string>;
}
export interface NotificationAlert {
  key: string;
  title: string;
  severity: string;
  last_sent_at: string | null;
  count: number;
  active: boolean;
}
export interface Incident {
  key: string;
  event: string;
  title: string;
  severity: string;
  since: string | null;
  count: number;
  source_id: string | null;
  source_name: string | null;
  next_check: string;
  acknowledged: { by: string; at: string } | null;
  failed_job?: { id: string; kind: string; state: string; stage: string | null; error_code: string | null; message: string; at: string | null } | null;
  last_good_snapshot?: { id: string; created_at: string } | null;
}
export interface Notifications {
  policy: NotificationPolicy;
  alerts: NotificationAlert[];
}
export interface AuditEntry {
  id: number;
  ts: string;
  actor: string;
  action: string;
  target: string | null;
  ip: string | null;
  detail: Record<string, unknown> | null;
  correlation_id: string | null;
}
export interface AppSettings {
  application: { timezone: string; default_schedule: string; demo_mode: boolean };
  defaults: { retention?: Partial<RetentionConfig>; verification?: Record<string, unknown>; [k: string]: unknown };
  runtime: { max_parallel_jobs: number; retry_attempts: number; restore_test_enabled: boolean; freshness_hours: number };
  infrastructure: { key: string; value: string; requires_restart: boolean; note: string }[];
  security: { session_hours: number; cookie_secure: boolean; login_max_attempts: number; allow_production_restore: boolean };
}
export interface FileEntry {
  name: string;
  type: "dir" | "file";
  size: number;
  files?: number;
  sha256?: string | null;
  path?: string;
}
export interface SetupIssue {
  severity: "error" | "warning" | "info";
  code: string;
  message: string;
}
export interface PreviewResult {
  ok: boolean;
  revision: number;
  directories: { name: string; remote_path: string; files?: number; bytes?: number; excluded_files?: number; excluded_bytes?: number; top_level?: { name: string; files: number }[]; error?: string }[];
  databases: { name: string; reachable: boolean; server?: string; error?: string }[];
  issues: SetupIssue[];
}
export interface SourceSetup {
  source_id: string;
  revision: number;
  preview: { job_id: string; state: string; finished_at: string | null; stale: boolean; ok: boolean | null; result: PreviewResult | null } | null;
  coverage_confirmed: { by: string; at: string } | null;
  issues: SetupIssue[];
  complete: boolean;
}
export interface StorageHealth {
  locations: { name: string; path: string; exists: boolean; marker: boolean; mount_point: string | null; free: number | null; total: number | null }[];
  warnings: SetupIssue[];
  ok: boolean;
}
export interface ObjectivesHistory {
  source_id: string;
  days: number;
  rpo_hours: number;
  rto_minutes: number | null;
  daily: { date: string; worst_age_hours: number | null; snapshots: number; met: boolean | null }[];
  restores: { at: string | null; kind: string; status: string; duration_seconds: number | null; met: boolean | null }[];
}
export interface SnapshotInventory {
  snapshot_id: string;
  storage_mode: string;
  file_count: number;
  logical_size: number;
  indexed_files: number;
  resources: { name: string; files: number; bytes: number; previous: { files: number; bytes: number } | null; expected: Partial<ExpectationsConfig> | null }[];
  expectations: { status: "suspect" | "note"; findings: { resource: string; code: string; message: string; suspect: boolean }[] } | null;
  previous_snapshot_id: string | null;
  storage_note: string;
}
export interface RetentionJobResult {
  maintenance?: boolean;
  removed: string[];
  kept: number;
  pruned: boolean;
  removed_details?: { id: string; created_at: string; logical_size: number; only_copy: boolean }[];
  reclaimed_logical_bytes?: number;
  preceding_backup?: { job_id: string; finished_at: string | null; trigger: string; snapshot_id: string | null; state: string } | null;
  suspect_snapshots?: string[];
}
export interface FileListing {
  empty_reason?: string;
  prefix: string;
  items: FileEntry[];
  total: number;
  page: number;
  page_size: number;
}
export interface Manifest {
  manifest: Record<string, unknown>;
  signature_valid: boolean;
}
export interface Compare {
  from: string;
  to: string;
  added: string[];
  removed: string[];
  changed: string[];
  counts: { added: number; removed: number; changed: number; unchanged: number };
}
export interface JobLog {
  id: number;
  ts: string;
  level: string;
  message: string;
}

/* ------------------------------------------------------------------ application-aware backups */
export type StageName = "preflight" | "lock" | "generate" | "artifacts" | "config" | "transfer" | "verify" | "commit" | "cleanup";
export interface ExecutionStage {
  name: StageName;
  status: "pending" | "running" | "completed" | "failed" | "cancelled";
  attempts: number;
  reused: boolean;
  reuse_count: number;
  duration_s: number | null;
  started_at: string | null;
  finished_at: string | null;
  retry_reason: string | null;
  error: { code?: string; message?: string; transient?: boolean } | null;
}
export interface ExecutionComponent {
  name: string;
  kind: "database" | "globals";
  generation: "pending" | "generating" | "generated" | "failed" | "disabled" | null;
  db_size_bytes: number | null;
  dump_bytes: number | null;
  transfer: "pending" | "completed" | "failed" | "n/a";
  error: { code?: string; message?: string } | { stage?: string; reason?: string } | null;
  pg_dump_runs: number;
}
export interface ExecutionDetail {
  components?: ExecutionComponent[];
  execution_id: string;
  job_id: string;
  source_id: string;
  provider: string;
  status: "running" | "completed" | "failed" | "cancelled";
  stages: ExecutionStage[];
  remote: { generation_runs: number; exit_code: number | null; launched_at: string | null; finished_at: string | null; quiesce_active: boolean; state: "not_started" | "running" | "finished" | "reused" | "failed" | "unknown" };
  artifacts: { name: string; kind: string; size: number; sha256: string; sensitive: boolean }[];
  application: { version?: string | null; edition?: string | null; image?: string | null; deployment_type?: string | null };
  remote_cleaned: boolean;
}
export interface ReadinessCheck {
  name: string;
  ok: boolean;
  detail: string;
  severity: "error" | "warning";
}
export interface Readiness {
  snapshot_id: string;
  status: "ready" | "ready_with_gaps" | "not_ready" | "unknown" | "not_applicable";
  reason?: string;
  checks: ReadinessCheck[];
  prerequisites: string[];
  instructions: { title: string; commands: string[] }[];
  backup_name?: string;
  restore_verification?: { status: string; at: string; duration_s: number | null } | null;
  source?: string;
}
export interface AppOverviewItem {
  source_id: string;
  name: string;
  enabled: boolean;
  provider: string;
  deployment: string;
  application: Snapshot["application"];
  consistency_class: ConsistencyClass | null;
  verification_class: VerificationClass | null;
  last_native_backup: { snapshot_id: string; at: string; size: number } | null;
  last_verified_backup: { snapshot_id: string; at: string; class: VerificationClass } | null;
  last_restore_verified: { snapshot_id: string; at: string } | null;
  last_restore_verification: { status: string; at: string; duration_s: number | null } | null;
  backup_age_seconds: number | null;
  rpo_hours: number;
  rpo_met: boolean;
  restore_readiness: Readiness["status"];
  missing_dependencies: { id: string; name: string; coverage: string; note: string }[];
  local_storage: { ok: boolean; free?: number; total?: number; error?: string };
  offsite: { repository: string; state: string; error: string | null }[];
  duration_trend: { job_id: string; at: string; state: string; duration_s: number | null; retries: number }[];
  retry_frequency: { runs: number; with_retries: number };
  active: { job_id: string; state: string } | null;
  next_run_at: string | null;
}
export interface DiscoveredInstall {
  container: string;
  container_id: string;
  image: string;
  edition: string;
  version: string | null;
  state: string | null;
  health: string | null;
  deployment_type: "docker" | "docker-compose";
  compose: { project: string; service: string; working_dir: string | null; config_files: string[] } | null;
  mounts: { type: string; source: string | null; destination: string; name: string | null }[];
  backup_path: string;
  backup_path_source: string;
  config_path: string;
  disk: { free_bytes?: number; total_bytes?: number };
  existing_backups: { name: string; size: number; mtime: number | null }[];
  external_dependencies: { id: string; name: string; coverage: string; evidence: string; note: string }[];
  runners_detected: string[];
  suggested_config: Partial<GitLabConfig>;
  incomplete: string[];
}

/* ------------------------------------------------------------------ infrastructure, coverage, groups */
export type CoverageStatus = "protected" | "partially_protected" | "not_protected" | "excluded" | "unsupported" | "unknown" | "not_applicable";
export interface Coverage {
  status: CoverageStatus;
  method: string | null;
  by: { source_id: string; name: string; kind: string; enabled: boolean }[];
  notes: string[];
  config?: CoverageStatus;
  last_backup_at?: string | null;
  age_seconds?: number | null;
  stale?: boolean | null;
  verification_class?: VerificationClass;
}
export interface ServerPolicy {
  max_concurrent_backups?: number | null;
  max_concurrent_database_backups?: number | null;
  max_concurrent_transfers?: number | null;
  max_per_instance?: number;
  min_free_disk_percent?: number | null;
  max_transfer_bandwidth_mbps?: number | null;
  defer_on_high_load?: boolean;
  load_threshold?: number | null;
  max_deferral_minutes?: number;
  window_start?: string | null;
  window_end?: string | null;
  window_timezone?: string | null;
  jitter_seconds?: number;
  priority?: number;
}
export interface InfraServer {
  id: string;
  name: string;
  connection_source_id: string;
  host: string | null;
  port: number | null;
  username: string | null;
  policy: ServerPolicy;
  discovery: { scheduled?: boolean; interval_hours?: number; docker?: { server_version?: string; engine_id?: string } };
  last_discovery_at: string | null;
  last_discovery_status: string | null;
  counts: Record<string, number>;
  missing: number;
}
export interface InfraNode {
  id: string;
  key: string;
  kind: "compose_project" | "service" | "container" | "volume" | "pg_instance" | "pg_database";
  name: string;
  status: "present" | "missing";
  excluded: boolean;
  parent_key: string | null;
  first_seen_at: string;
  last_seen_at: string;
  changed_at: string;
  missing_since: string | null;
  docker: Record<string, unknown> & { image?: string; image_digests?: string[]; state?: string; health?: string | null; mounts?: { type: string; source: string | null; destination: string; name: string | null }[]; compose?: { project?: string; service?: string; config_files?: string[]; working_dir?: string | null } | null; config_files?: string[]; working_dir?: string | null; replicas?: number; running?: number; services?: string[]; images?: string[]; container?: string; signals?: string[]; tools?: Record<string, string> };
  pg: Record<string, unknown> & { status?: string; server_version?: string; size_bytes?: number | null; owner?: string; extensions?: string[]; backup_ready?: boolean | null; problems?: string[] };
}
export interface InfraTree {
  server_id: string;
  compose_projects: (InfraNode & { services: (InfraNode & { containers: InfraNode[]; postgres: InfraNode[] })[]; volumes: InfraNode[] })[];
  standalone: (InfraNode & { postgres: InfraNode[] })[];
  volumes: InfraNode[];
  postgres_instances: (InfraNode & { databases: InfraNode[] })[];
  counts: Record<string, number>;
}
export interface InfraCoverage {
  resources: Record<string, Coverage>;
  summary: InfraServerSummary;
  evaluated_at: string;
}
export interface InfraServerSummary {
  server_id: string;
  name?: string;
  compose_projects: number;
  postgres_instances: number;
  databases: number;
  protected_databases: number;
  unprotected_databases: number;
  excluded_databases: number;
  partially_protected_projects: number;
  failed_sources: string[];
  stale_backups: number;
  restore_verified_backups: number;
  coverage_percent: { databases: number | null; volumes: number | null; compose_projects: number | null };
  last_discovery_at?: string | null;
  last_discovery_status?: string | null;
}
export interface InfraSummary {
  totals: Record<string, number | string[] | null> & { registered_servers: number; failed_sources: string[]; database_coverage_percent: number | null };
  servers: InfraServerSummary[];
  definition: string;
}
export interface InfraRun {
  id: string;
  job_id: string | null;
  status: string;
  started_at: string;
  finished_at: string | null;
  counts: Record<string, number> | null;
  diff: Record<string, { key: string; kind: string; name: string; from?: unknown; to?: unknown }[]> | null;
  warnings: string[];
  error: string | null;
}
export interface PgInstanceDetail {
  id: string;
  key: string;
  server_id: string;
  name: string;
  status: string;
  container: string | null;
  compose: { project?: string; service?: string } | null;
  state: string | null;
  pg: InfraNode["pg"];
  tools: Record<string, string> | null;
  coverage: Coverage | null;
  databases: (InfraNode["pg"] & { id: string; name: string; status: string; excluded: boolean; coverage: Coverage | null })[];
  totals: { databases: number; size_bytes: number; protected: number };
  sources: string[];
  last_successful_backup: string | null;
  next_run_at: string | null;
  trend: { source_id: string; snapshot_id: string; at: string; size_bytes: number; duration_s: number | null; verification_class: VerificationClass; partial: boolean }[];
}
export interface PgDiscovery {
  instance: { container: string; server_version: string; client_version: string; user: string; superuser: boolean; bypass_rls: boolean; port: number; confirmed: boolean; unsupported_names: number };
  databases: { name: string; size_bytes: number | null; owner: string; encoding: string; collate: string; ctype: string; can_connect: boolean; approved: boolean; excluded: boolean; in_scope: boolean; extensions: string[]; backup_ready: boolean | null; problems: string[]; large_objects?: number }[];
  scope: { selected: string[]; new_unprotected: string[]; missing_approved: string[]; excluded: string[]; inaccessible: string[] };
}
export type GroupExecution = "RUNNING" | "SUCCESSFUL" | "PARTIALLY_SUCCESSFUL" | "FAILED" | "CANCELLED" | "NOT_RUN";
export type GroupProtection = "PROTECTED" | "PARTIALLY_PROTECTED" | "NOT_PROTECTED";
export interface GroupComponent {
  id: string;
  source_id: string;
  label: string;
  role: string;
  required: boolean;
  position: number;
  depends_on: string[];
  source_enabled: boolean;
  provider: string;
  last_snapshot_id: string | null;
  last_backup_at: string | null;
  age_seconds: number | null;
  rpo_hours: number;
  stale: boolean;
  partial: boolean;
  protected: boolean;
  verification_class: VerificationClass | null;
  consistency_class: ConsistencyClass | null;
  last_job_state: string | null;
  last_job_id: string | null;
}
export interface GroupRun {
  id: string;
  group_id: string;
  trigger: string;
  retry_of: string | null;
  state: string;
  components: Record<string, { state: string; job_id: string | null; snapshot_id: string | null; error: string | null; reused: boolean; adopted: boolean; source_id: string }>;
  requested_by: string | null;
  started_at: string;
  finished_at: string | null;
  summary: string | null;
}
export interface GroupOverview {
  id: string;
  name: string;
  description: string;
  server_id: string | null;
  compose_project: string | null;
  enabled: boolean;
  schedule: Partial<ScheduleConfig>;
  options: { reuse_recent_minutes?: number };
  next_run_at: string | null;
  components: GroupComponent[];
  protection: GroupProtection;
  execution: GroupExecution;
  stale: boolean;
  verification_required: boolean;
  coverage_gaps: string[];
  last_successful_run_at: string | null;
  last_run: GroupRun | null;
  recovery_readiness: "ready" | "ready_with_gaps" | "not_ready";
  note: string;
}

// ---------------------------------------------------------------------------------------------- Read-only Backup Export
export type ExportGeneration = "ok" | "overdue" | "failed_reported" | "unknown";
export type ExportImporting = "ok" | "lagging" | "failing" | "idle";
export type ExportConnection = "ok" | "failing" | "hostkey_mismatch" | "never";
export interface ExportEvaluation {
  generation: ExportGeneration;
  importing: ExportImporting;
  connection: ExportConnection;
  last_export_at: string | null;
  last_imported_export_at: string | null;
  pending: number;
  failed: number;
  expected_interval_hours: number;
  reported_last_success: string | null;
  reported_failure: string | null;
  status_age_seconds: number | null;
}
export interface ExportSourceSummary {
  source_id: string;
  name: string;
  enabled: boolean;
  export_source_id: string | null;
  provider: string | null;
  evaluation: ExportEvaluation;
  latest_export: { export_id: string; completed_at: string; size_bytes: number; state: string } | null;
  last_snapshot: { id: string; created_at: string; size_bytes: number; consistency_class: ConsistencyClass; verification_class: VerificationClass } | null;
  last_job: { id: string; state: string; created_at: string } | null;
}
export interface ExportCoverageRow {
  export_source_id: string;
  provider: string | null;
  reported_enabled: boolean | null;
  status: "confirmed" | "stale" | "unknown" | "failing" | "not_imported_yet" | "configured_not_imported";
  source_id: string | null;
}
export interface ExportServer {
  id: string;
  name: string;
  connection_mode: "READ_ONLY_EXPORT";
  connection_source_id: string;
  host: string;
  port: number;
  username: string;
  production_server_id: string | null;
  discovery_interval_minutes: number;
  host_key_approved: boolean;
  key_fingerprint: string | null;
  connection: { last_connect_at: string | null; last_connect_ok: boolean | null; error: string | null; host_key_state: "unknown" | "ok" | "mismatch" };
  reported: { status_fetched_at: string | null; status_generated_at: string | null; note: string };
  sources: ExportSourceSummary[];
  inventory?: { sources?: { id: string; provider: string; enabled: boolean; available_exports: number; latest_export_id: string | null; retention?: { minimum_age_hours: number; keep_last_successful: number } }[]; toolkit_version?: string };
  schedules?: { sources?: { id: string; on_calendar: string; expected_interval_hours: number }[] };
  health?: { sources?: { id: string; last_status: string | null; last_success: string | null; last_failure_category: string | null; last_failure_at: string | null }[]; storage?: { export_free_percent: number | null; storage_pressure: boolean } };
  unimported_sources?: { id: string; provider: string }[];
  coverage?: { sources: ExportCoverageRow[]; infrastructure: "unknown"; note: string };
}
export interface ExportCatalogRow {
  id: string;
  export_id: string;
  state: "discovered" | "importing" | "imported" | "failed" | "expired" | "rejected" | "skipped";
  completed_at: string;
  size_bytes: number;
  artifacts: number;
  snapshot_id: string | null;
  imported_at: string | null;
  attempts: number;
  error_code: string | null;
  error: string | null;
  job_id: string | null;
}
export interface ExportSourceDetail extends ExportSourceSummary {
  catalog: ExportCatalogRow[];
  transfer_history: { id: string; kind: string; state: string; trigger: string; created_at: string; finished_at: string | null; bytes_done: number; error: Record<string, unknown> | null }[];
  snapshots: { id: string; created_at: string; size_bytes: number; consistency_class: ConsistencyClass; verification_class: VerificationClass; status: string; restore_test: string | null }[];
  producer_report: { id: string; last_status: string | null; last_success: string | null; last_failure_category: string | null } | null;
  producer_schedule: { id: string; on_calendar: string; expected_interval_hours: number } | null;
  note: string;
}
export interface ExportSetup {
  public_key: string;
  key_fingerprint: string;
  authorized_keys_line: string;
  steps: { title: string; commands: string[]; note?: string }[];
  host_key_approved: boolean;
}
export interface ExportRegistered extends ExportSetup {
  server_id: string;
  connection_source_id: string;
}
export interface ExportMigration {
  steps: { key: string; label: string; done: boolean; verified_by: string }[];
  legacy_sources: { source_id: string; name: string; enabled: boolean; schedule_enabled: boolean; health: string; health_checked_at: string | null }[];
  security_complete: boolean;
  note: string;
}

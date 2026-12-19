"""Application settings (environment) and the validated source configuration schema (YAML / API)."""

from __future__ import annotations

import re
from datetime import time
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}$")
DB_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}$")
RES_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$")
USER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.@-]{0,63}$")
HOST_RE = re.compile(r"^[A-Za-z0-9]([A-Za-z0-9.:-]{0,253}[A-Za-z0-9])?$")


class Settings(BaseSettings):
    """Process-level settings, supplied by environment variables (see .env.example)."""

    model_config = SettingsConfigDict(env_prefix="BC_", extra="ignore")

    # storage layout inside the containers (bind-mounted from BACKUP_ROOT on the host)
    data_dir: Path = Path("/app/data")
    staging_dir: Path = Path("/backups/staging")
    verified_dir: Path = Path("/backups/verified")
    quarantine_dir: Path = Path("/backups/quarantine")
    repositories_dir: Path = Path("/backups/repositories")
    recovery_dir: Path = Path("/backups/recovery")
    exports_dir: Path = Path("/backups/exports")
    logs_dir: Path = Path("/app/logs")
    host_backup_root: str = "(unknown)"  # informational only: BACKUP_ROOT as seen on the host
    require_storage_markers: bool = True  # refuse to run if the bind mounts are not the real storage

    storage_mode: Literal["restic", "filesystem"] = "restic"
    restic_password_file: Path = Path("/run/secrets/restic_password")
    signing_key_file: Path = Path("/run/secrets/manifest_signing_key")
    offsite_key_file: Path = Path("/run/secrets/offsite_key")
    s3_allowed_endpoints: str = ""  # comma-separated hostnames explicitly approved for custom endpoints
    offsite_max_bps: int = Field(default=0, ge=0)  # 0 disables upload bandwidth limiting
    offsite_workers: int = Field(default=1, ge=0, le=4)  # 0 pauses cloud workers while local backups continue
    require_setup_for_protected: bool = False  # BC_REQUIRE_SETUP_FOR_PROTECTED: a source is only "protected" once its coverage is confirmed and its offsite targets tested
    maintenance_window: str | None = None  # BC_MAINTENANCE_WINDOW "HH:MM-HH:MM" in the app timezone: when prune and full repository checks may start
    heartbeat_url: str | None = None  # BC_HEARTBEAT_URL: https URL pinged every maintenance run while scheduler and worker are alive
    metadata_backup_dir: Path | None = None  # BC_METADATA_BACKUP_DIR: enables encrypted metadata.db backups (must be outside data_dir)
    metadata_backup_offsite: bool = False  # also upload the (already encrypted) archives to every enabled offsite repository
    metadata_backup_keep: int = Field(default=14, ge=1, le=365)
    metadata_backup_interval_hours: int = Field(default=24, ge=1, le=720)
    config_file: Path = Path("/app/config/backup.yaml")
    secrets_dir: Path = Path("/run/secrets")

    timezone: str = "Asia/Tehran"
    backup_schedule: str = "03:00"
    retention_daily: int = 14
    retention_weekly: int = 8
    retention_monthly: int = 12
    retention_yearly: int = 2
    failed_staging_days: int = 7
    max_parallel_jobs: int = 1
    retry_attempts: int = 3
    retry_base_seconds: int = 60
    restore_test_enabled: bool = True
    min_free_bytes: int = 5 * 1024**3
    min_free_percent: float = 5.0
    lease_seconds: int = 90
    heartbeat_seconds: int = 15
    freshness_hours: int = 30
    misfire_grace_seconds: int = 6 * 3600

    # restore-test database (isolated Compose service)
    restore_db_host: str = "restore-db"
    restore_db_port: int = 5432
    restore_db_user: str = "restore_admin"
    restore_db_password_file: Path = Path("/run/secrets/restore_db_password")
    restore_timeout_seconds: int = 3600

    # security
    cookie_secure: bool = False
    session_hours: int = 12
    login_max_attempts: int = 5
    login_window_seconds: int = 900
    allow_production_restore: bool = False
    cors_origins: str = ""
    demo_mode: bool = False
    metrics_token_file: Path | None = None
    pg_bin_root: Path = Path("/usr/lib/postgresql")

    @property
    def db_path(self) -> Path:
        return self.data_dir / "metadata.db"

    @property
    def db_url(self) -> str:
        return f"sqlite:///{self.db_path}"

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        ZoneInfo(v)
        return v


@lru_cache
def get_settings() -> Settings:
    return Settings()


def reset_settings_cache() -> None:
    get_settings.cache_clear()


# --------------------------------------------------------------------------- source configuration


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def _abs_path(v: str, what: str) -> str:
    if not v.startswith("/") or "\x00" in v or "\n" in v:
        raise ValueError(f"{what} must be an absolute path")
    if ".." in v.split("/"):
        raise ValueError(f"{what} must not contain '..'")
    return v


class SSHConfig(Strict):
    host: str
    port: int = Field(default=22, ge=1, le=65535)
    username: str
    private_key_path: str
    known_hosts_path: str
    strict_host_key_checking: bool = True
    connect_timeout: int = Field(default=30, ge=1, le=600)
    remote_tmp_dir: str = "/var/tmp"  # noqa: S108  # unique per-job staging dirs are created below this
    # "ssh": the classic channel (remote commands, rsync). "read_only_export": SFTP only, against the restricted account of the backup-export toolkit;
    # no remote command is ever run in this mode (SSHClient and rsync refuse), and there is no fallback to "ssh".
    mode: Literal["ssh", "read_only_export"] = "ssh"

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        if not HOST_RE.match(v) or v.startswith("-"):
            raise ValueError("invalid host")
        return v

    @field_validator("username")
    @classmethod
    def _user(cls, v: str) -> str:
        if not USER_RE.match(v):
            raise ValueError("invalid ssh username")
        return v

    @field_validator("remote_tmp_dir")
    @classmethod
    def _tmp(cls, v: str) -> str:
        return _abs_path(v, "remote_tmp_dir").rstrip("/") or "/"

    @model_validator(mode="after")
    def _strict(self) -> SSHConfig:
        if not self.strict_host_key_checking:
            raise ValueError("strict_host_key_checking=false is not permitted")
        return self


class DatabaseConfig(Strict):
    name: str
    enabled: bool = True
    required: bool = True
    # application-level verification (Level 5)
    required_schemas: list[str] = []
    required_tables: list[str] = []
    required_extensions: list[str] = []
    min_row_counts: dict[str, int] = {}
    queries: list[ValidationQuery] = []
    media_references: list[MediaReference] = []

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not DB_NAME_RE.match(v):
            raise ValueError("invalid database name")
        return v


class ValidationQuery(Strict):
    name: str
    sql: str
    min_rows: int | None = None  # number of result rows required
    equals: str | None = None  # first column of first row, compared as text

    @field_validator("sql")
    @classmethod
    def _readonly(cls, v: str) -> str:
        s = v.strip().rstrip(";").strip()
        if ";" in s or not re.match(r"(?is)^(select|with)\b", s):
            raise ValueError("validation queries must be a single SELECT/WITH statement")
        return s


class MediaReference(Strict):
    """Check that file paths referenced from the database exist in a synced directory."""

    name: str
    query: str  # must return one text column of relative paths
    directory: str  # name of a configured directory resource
    strip_prefix: str = ""
    max_missing_ratio: float = Field(0.0, ge=0, le=1)
    sample_limit: int = Field(default=10000, ge=1, le=1_000_000)

    @field_validator("query")
    @classmethod
    def _q(cls, v: str) -> str:
        return ValidationQuery(name="x", sql=v).sql


DatabaseConfig.model_rebuild()


class PostgresConfig(Strict):
    mode: Literal["host", "docker", "tunnel"] = "host"
    host: str = "localhost"
    port: int = Field(default=5432, ge=1, le=65535)
    username: str
    password_file: str | None = None  # local file (secret) on the backup server; sent over SSH stdin
    format: Literal["custom"] = "custom"
    compression: int = Field(default=6, ge=0, le=9)
    backup_globals: bool = True
    globals_role_passwords: bool = False  # True needs a superuser; default keeps role hashes out of backups
    docker_container: str | None = None  # mode=docker: container name (docker exec on the remote)
    nice: int = Field(default=10, ge=0, le=19)
    databases: list[DatabaseConfig]

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        if not HOST_RE.match(v) or v.startswith("-"):
            raise ValueError("invalid host")
        return v

    @field_validator("username")
    @classmethod
    def _user(cls, v: str) -> str:
        if not USER_RE.match(v):
            raise ValueError("invalid postgres username")
        return v

    @field_validator("docker_container")
    @classmethod
    def _c(cls, v: str | None) -> str | None:
        if v is not None and not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$", v):
            raise ValueError("invalid container name")
        return v

    @model_validator(mode="after")
    def _chk(self) -> PostgresConfig:
        if self.mode == "docker" and not self.docker_container:
            raise ValueError("docker_container is required for mode=docker")
        names = [d.name for d in self.databases]
        if len(set(names)) != len(names):
            raise ValueError("duplicate database names")
        return self


class ExpectationsConfig(Strict):
    """What a healthy copy of this directory looks like. Violations never delete data: `warn` flags the snapshot (retention
    then ignores it as a basis for pruning), `fail` quarantines the backup before publication."""

    min_files: int | None = Field(default=None, ge=0)
    min_bytes: int | None = Field(default=None, ge=0)
    required_paths: list[str] = []  # paths relative to the directory; a directory entry matches everything below it
    max_shrink_percent: int | None = Field(default=None, ge=1, le=100)  # vs the previous snapshot, files or bytes
    allow_empty: bool = False  # an empty directory is expected (silences the first-run empty note)
    action: Literal["warn", "fail"] = "warn"

    @field_validator("required_paths")
    @classmethod
    def _rp(cls, v: list[str]) -> list[str]:
        out = []
        for p in v:
            p = p.strip().strip("/")
            if not p or p.startswith("-") or "\x00" in p or "\n" in p or ".." in p.split("/"):
                raise ValueError("invalid required path")
            out.append(p)
        return out


class DirectoryConfig(Strict):
    name: str
    remote_path: str
    required: bool = True
    incremental: bool = True
    excludes: list[str] = []
    symlinks: Literal["skip", "preserve_safe"] = "skip"  # preserve_safe: keep links that stay inside the tree, drop the rest
    bandwidth_limit_kbps: int | None = Field(default=None, ge=1)
    timeout_seconds: int = Field(default=600, ge=10)
    verify_archives: bool = True
    expectations: ExpectationsConfig = Field(default_factory=ExpectationsConfig)

    @field_validator("name")
    @classmethod
    def _name(cls, v: str) -> str:
        if not RES_NAME_RE.match(v) or v in {"databases", "docker"}:
            raise ValueError("invalid or reserved directory resource name")
        return v

    @field_validator("remote_path")
    @classmethod
    def _p(cls, v: str) -> str:
        v = _abs_path(v, "remote_path")
        if v.rstrip("/") == "":
            raise ValueError("refusing to back up the filesystem root")
        return v.rstrip("/") + "/"

    @field_validator("excludes")
    @classmethod
    def _ex(cls, v: list[str]) -> list[str]:
        for p in v:
            if p.startswith("-") or "\n" in p or "\x00" in p:
                raise ValueError("invalid exclude pattern")
        return v


class DockerConfig(Strict):
    """Docker workloads on the production host: named volumes, bind mounts and container/compose configuration."""

    containers: list[str] = []  # containers whose mounts and configuration are discovered with `docker inspect`
    volumes: list[str] = []  # additional named volumes to archive
    include_volumes: bool = True  # archive the named volumes mounted by `containers`
    include_bind_mounts: bool = True  # sync the host paths bind-mounted into `containers` (like a directory resource)
    include_config: bool = True  # save `docker inspect` output for each container
    compose_files: list[str] = []  # absolute paths of compose / env files on the host to copy
    exclude_bind_paths: list[str] = []  # host paths never backed up even if mounted (secrets, sockets, caches)
    helper_image: str = "alpine"  # must already exist on the host (tar runs in a throwaway container; nothing is pulled)
    consistency: Literal["none", "pause", "stop"] = "none"  # applied to `containers` while data is copied
    volume_timeout_seconds: int = Field(default=3600, ge=60)

    @field_validator("containers", "volumes")
    @classmethod
    def _names(cls, v: list[str]) -> list[str]:
        for n in v:
            if not RES_NAME_RE.match(n):
                raise ValueError(f"invalid docker name: {n!r}")
        if len(set(v)) != len(v):
            raise ValueError("duplicate names")
        return v

    @field_validator("compose_files", "exclude_bind_paths")
    @classmethod
    def _paths(cls, v: list[str]) -> list[str]:
        return [_abs_path(p, "path") for p in v]

    @field_validator("helper_image")
    @classmethod
    def _img(cls, v: str) -> str:
        if not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,200}$", v):
            raise ValueError("invalid image reference")
        return v

    @model_validator(mode="after")
    def _chk(self) -> DockerConfig:
        if not self.containers and not self.volumes and not self.compose_files:
            raise ValueError("docker needs at least one container, volume or compose file")
        if self.consistency != "none" and not self.containers:
            raise ValueError("pause/stop consistency needs containers")
        return self


GITLAB_SKIP_TOKENS = ("db", "uploads", "builds", "artifacts", "lfs", "terraform_state", "registry", "pages", "repositories", "packages", "ci_secure_files", "external_diffs")


HOOK_EVENTS = ("before_backup", "after_generation", "before_transfer", "after_verification", "on_failure", "on_cancel", "after_storage")


class HookConfig(Strict):
    """An administrator-defined command run on the production host at a lifecycle event. argv only (never a shell string), absolute
    executable path, bounded runtime. Only administrators can save a source, so untrusted users can never define one."""

    name: str
    argv: list[str]
    timeout_seconds: int = Field(default=60, ge=1, le=3600)
    on_failure: Literal["fail", "warn"] = "fail"  # events on_failure / on_cancel / after_storage can only warn

    @field_validator("name")
    @classmethod
    def _n(cls, v: str) -> str:
        if not RES_NAME_RE.match(v):
            raise ValueError("invalid hook name")
        return v

    @field_validator("argv")
    @classmethod
    def _argv(cls, v: list[str]) -> list[str]:
        if not v or not v[0].startswith("/"):
            raise ValueError("hook commands must use an absolute executable path")
        if len(v) > 32 or any(("\x00" in a or "\n" in a or len(a) > 1024) for a in v):
            raise ValueError("invalid hook argument")
        return v


class RestoreVerificationConfig(Strict):
    """Optional Level 3: restore a backup into a throwaway GitLab on a SEPARATE host. The host is another registered source (its SSH
    credentials and pinned host key are reused); it must not be the production host or share its Docker engine."""

    host_source: str
    work_dir: str = "/var/lib/bc-restore"
    image: str | None = None  # full image reference (e.g. a registry mirror); default gitlab/gitlab-<edition>:<version>-<edition>.0
    pull_image: bool = True
    memory: str = "6g"
    cpus: float = Field(default=2.0, ge=0.5, le=64)
    startup_timeout_seconds: int = Field(default=1800, ge=60, le=6 * 3600)
    restore_timeout_seconds: int = Field(default=7200, ge=60, le=48 * 3600)
    min_free_gb: int = Field(default=20, ge=1, le=100000)
    sample_projects: int = Field(default=3, ge=0, le=10)

    @field_validator("host_source")
    @classmethod
    def _hs(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError("host_source must be a source id")
        return v

    @field_validator("work_dir")
    @classmethod
    def _wd(cls, v: str) -> str:
        v = _abs_path(v, "work_dir").rstrip("/")
        if not re.match(r"^/[A-Za-z0-9_./-]+$", v) or v.count("/") < 2:
            raise ValueError("work_dir must be an absolute path of at least two components made of [A-Za-z0-9_./-]")
        return v

    @field_validator("memory")
    @classmethod
    def _mem(cls, v: str) -> str:
        if not re.match(r"^[1-9][0-9]{0,4}[mg]$", v):
            raise ValueError("memory must look like 6g or 4096m")
        return v

    @field_validator("image")
    @classmethod
    def _img(cls, v: str | None) -> str | None:
        if v is not None and not re.match(r"^[A-Za-z0-9][A-Za-z0-9_.:/@-]{0,200}$", v):
            raise ValueError("invalid image reference")
        return v


class ApplicationBase(Strict):
    """Fields shared by every application-aware provider: timeouts, stage retries, hooks, acknowledged dependencies."""

    remove_remote_artifact: bool = True  # remove generated artifacts from the application's own directories once durably stored
    backup_timeout_seconds: int = Field(default=6 * 3600, ge=300, le=7 * 86400)
    transfer_timeout_seconds: int = Field(default=6 * 3600, ge=300, le=7 * 86400)
    stage_retry_attempts: int = Field(default=3, ge=1, le=10)
    stage_retry_base_seconds: int = Field(default=30, ge=1, le=3600)
    acknowledged_dependencies: list[str] = []  # external dependencies the administrator states are protected elsewhere
    hooks: dict[str, list[HookConfig]] = {}  # event -> commands (see HOOK_EVENTS)

    @field_validator("hooks")
    @classmethod
    def _hooks(cls, v: dict[str, list[HookConfig]]) -> dict[str, list[HookConfig]]:
        for event, items in v.items():
            if event not in HOOK_EVENTS:
                raise ValueError(f"unknown hook event {event!r}; allowed: {', '.join(HOOK_EVENTS)}")
            if len(items) > 5 or len({h.name for h in items}) != len(items):
                raise ValueError(f"at most 5 uniquely named hooks per event ({event})")
        return v

    @field_validator("acknowledged_dependencies")
    @classmethod
    def _deps(cls, v: list[str]) -> list[str]:
        for d in v:
            if not re.match(r"^[a-z0-9_-]{1,40}$", d):
                raise ValueError(f"invalid dependency id {d!r}")
        return v


class ContainerApplication(ApplicationBase):
    """An application that runs in a Docker container or Compose service reached with `docker exec` / `docker compose exec`."""

    deployment: Literal["docker", "docker-compose"] = "docker"
    container: str | None = None  # deployment=docker
    compose_file: str | None = None  # deployment=docker-compose (absolute path on the host)
    compose_project_directory: str | None = None
    compose_project: str | None = None
    compose_service: str | None = None

    @field_validator("container", "compose_project", "compose_service")
    @classmethod
    def _name(cls, v: str | None) -> str | None:
        if v is not None and not RES_NAME_RE.match(v):
            raise ValueError(f"invalid docker name: {v!r}")
        return v

    @field_validator("compose_file", "compose_project_directory")
    @classmethod
    def _abs(cls, v: str | None) -> str | None:
        return None if v is None else _abs_path(v, "path")

    @model_validator(mode="after")
    def _deployment(self) -> ContainerApplication:
        if self.deployment == "docker" and not self.container:
            raise ValueError("deployment docker needs `container`")
        if self.deployment == "docker-compose" and not (self.compose_file and self.compose_service):
            raise ValueError("deployment docker-compose needs `compose_file` and `compose_service`")
        return self


class GitLabConfig(ContainerApplication):
    """GitLab (CE/EE) running in Docker or Docker Compose on the production host, backed up with `gitlab-backup create`.
    Names and paths are validated here and quoted again at command construction; nothing is taken from the host without validation."""

    type: Literal["gitlab"] = "gitlab"
    backup_path: str = "/var/opt/gitlab/backups"  # inside the container (gitlab_rails['backup_path'])
    config_path: str = "/etc/gitlab"  # inside the container: gitlab.rb, gitlab-secrets.json, ssl/, trusted-certs/, ssh host keys
    strategy: Literal["default", "copy"] = "default"  # copy: STRATEGY=copy (needs temporary space, avoids "file changed as we read it")
    skip: list[str] = []  # SKIP=... components that are NOT part of the native backup
    extra_files: list[str] = []  # absolute host paths archived with the configuration (compose file, .env, ...)
    include_config: bool = True
    consistency: Literal["none", "quiesce_workers"] = "none"  # quiesce_workers: stop puma+sidekiq during generation (explicit maintenance mode)
    restore_verification: RestoreVerificationConfig | None = None  # optional Level 3 (isolated restore on another host)
    capture_inventory: bool = True  # read-only row counts / sample project paths from GitLab's database, used to validate a restore

    @field_validator("backup_path", "config_path")
    @classmethod
    def _inside(cls, v: str) -> str:
        return _abs_path(v, "path")

    @field_validator("extra_files")
    @classmethod
    def _files(cls, v: list[str]) -> list[str]:
        return [_abs_path(p, "path") for p in v]

    @field_validator("skip")
    @classmethod
    def _skip(cls, v: list[str]) -> list[str]:
        bad = [t for t in v if t not in GITLAB_SKIP_TOKENS]
        if bad:
            raise ValueError(f"unknown SKIP component(s) {bad}; allowed: {', '.join(GITLAB_SKIP_TOKENS)}")
        if len(set(v)) != len(v):
            raise ValueError("duplicate skip components")
        return v



_DBNAME_BAD = re.compile(r"[\x00-\x1f\x7f]")


def check_database_name(v: str) -> str:
    """Any PostgreSQL database name is acceptable as DATA (it is always passed as a quoted conninfo value, never as a bare argument), but
    control characters and names longer than the 63 bytes PostgreSQL allows are rejected."""
    if not v or len(v.encode()) > 63 or _DBNAME_BAD.search(v):
        raise ValueError(f"invalid database name {v!r}")
    return v


class PostgresLogicalConfig(ContainerApplication):
    """PostgreSQL in a container, backed up with pg_dump (custom format) and optional pg_dumpall --globals-only. Logical backups only:
    no WAL, no PITR, no physical copy of the data directory, nothing on the server is paused, stopped or reconfigured."""

    type: Literal["postgresql_logical"] = "postgresql_logical"
    infra_resource_key: str | None = None  # stable key of the discovered instance (coverage, discovery link)
    maintenance_database: str = "postgres"  # database used for catalog queries and the globals dump (not backed up unless approved)
    host: str = ""  # "" = Unix socket inside the container; otherwise a host as seen from inside it (e.g. 127.0.0.1)
    port: int = Field(default=5432, ge=1, le=65535)
    username: str
    auth: Literal["none", "password_file", "container_file"] = "none"  # none = trust/peer over the socket
    password_file: str | None = None  # local secret file on the backup server (write-only via the API); sent over SSH stdin, never argv or disk
    container_password_file: str | None = None  # absolute path INSIDE the container (Docker secret); read there, never copied
    databases: list[str] = []  # approved databases
    exclude_databases: list[str] = []  # never backed up and never reported as unprotected
    auto_include_new: bool = False  # include databases created later without asking (off unless an administrator enables it)
    compression: int = Field(default=6, ge=0, le=9)
    globals_enabled: bool = True
    globals_role_passwords: bool = False  # True needs a superuser and puts password hashes in the artifact
    nice: int = Field(default=10, ge=0, le=19)
    instance_slots: int = Field(default=1, ge=1, le=8)  # dumps of this instance that Backup Center runs may have in flight at once (default: sequential)
    lock_wait_timeout_seconds: int = Field(default=60, ge=1, le=3600)  # pg_dump --lock-wait-timeout: bounded waits instead of blocking
    verify_archives: bool = True  # pg_restore --list on the transferred dump
    expected_extensions: dict[str, list[str]] = {}  # database -> extensions that must be present (recovery prerequisites)

    @field_validator("host")
    @classmethod
    def _host(cls, v: str) -> str:
        if v and (not HOST_RE.match(v) or v.startswith("-")):
            raise ValueError("invalid host")
        return v

    @field_validator("username")
    @classmethod
    def _user(cls, v: str) -> str:
        if not USER_RE.match(v):
            raise ValueError("invalid postgres username")
        return v

    @field_validator("maintenance_database")
    @classmethod
    def _maint(cls, v: str) -> str:
        return check_database_name(v)

    @field_validator("databases", "exclude_databases")
    @classmethod
    def _dbs(cls, v: list[str]) -> list[str]:
        for n in v:
            check_database_name(n)
        if len(set(v)) != len(v):
            raise ValueError("duplicate database names")
        return v

    @field_validator("container_password_file")
    @classmethod
    def _cpf(cls, v: str | None) -> str | None:
        return None if v is None else _abs_path(v, "container_password_file")

    @model_validator(mode="after")
    def _pg(self) -> PostgresLogicalConfig:
        if set(self.databases) & set(self.exclude_databases):
            raise ValueError("a database cannot be both approved and excluded")
        if self.auth == "container_file" and not self.container_password_file:
            raise ValueError("auth container_file needs container_password_file")
        return self


class ComposeConfigConfig(ApplicationBase):
    """Deployment configuration of a Docker Compose project: an explicit, reviewed list of files plus sanitised deployment metadata.
    The project directory is never copied wholesale, and nothing is executed (no `docker compose config`, no `up`)."""

    type: Literal["compose_config"] = "compose_config"
    project: str
    infra_resource_key: str | None = None
    config_files: list[str] = []  # compose files and overrides (absolute paths)
    env_files: list[str] = []  # explicitly approved environment files (may hold secrets: stored encrypted, download needs acknowledgement)
    extra_files: list[str] = []  # other approved application configuration files
    include_metadata: bool = True  # images, tags, digests, mounts, networks, env variable NAMES; never env values

    @field_validator("project")
    @classmethod
    def _p(cls, v: str) -> str:
        if not RES_NAME_RE.match(v):
            raise ValueError("invalid compose project name")
        return v

    @field_validator("config_files", "env_files", "extra_files")
    @classmethod
    def _files(cls, v: list[str]) -> list[str]:
        out = [_abs_path(p, "path") for p in v]
        if any(p.endswith("/") for p in out):
            raise ValueError("directories are not accepted: list files explicitly")
        return out

    @model_validator(mode="after")
    def _chk(self) -> ComposeConfigConfig:
        if not (self.config_files or self.env_files or self.extra_files or self.include_metadata):
            raise ValueError("nothing to capture")
        return self


EXPORT_PROVIDERS = ("postgresql_logical", "gitlab", "files")


class ExportImportConfig(ApplicationBase):
    """Central side of a Read-only Backup Export: imports completed exports that the production server generated and published by itself.
    Backup Center runs nothing on that server. `export_source_id` is the id the production administrator gave the source in /etc/backup-export/config.yaml."""

    type: Literal["export_import"] = "export_import"
    export_source_id: str | None = None  # None: the server's inventory/connection source (no backups of its own)
    export_provider: Literal["postgresql_logical", "gitlab", "files"] | None = None
    server_id: str | None = None  # the production server_id the exports must carry (a mismatch is refused)
    expected_interval_hours: int = Field(default=24, ge=1, le=24 * 90)  # when no schedule is published
    discovery_interval_minutes: int = Field(default=30, ge=5, le=1440)  # how often the scheduler looks for newly published exports (a read-only SFTP listing)
    max_manifest_bytes: int = Field(default=1 << 20, ge=1024, le=16 << 20)
    max_artifact_bytes: int = Field(default=2 << 40, ge=1 << 20, le=64 << 40)
    max_exports_listed: int = Field(default=500, ge=10, le=5000)
    import_policy: Literal["all_missing", "latest_only"] = "all_missing"  # latest_only skips older unimported exports (marked 'skipped')

    @field_validator("export_source_id")
    @classmethod
    def _sid(cls, v: str | None) -> str | None:
        if v is not None and not ID_RE.match(v):
            raise ValueError("export_source_id must match [a-z0-9][a-z0-9_-]*")
        return v

    @model_validator(mode="after")
    def _chk(self) -> ExportImportConfig:
        if self.hooks:
            raise ValueError("hooks run remote commands and are not available in Read-only Export mode")
        if (self.export_source_id is None) != (self.export_provider is None):
            raise ValueError("export_source_id and export_provider go together (omit both for the server's inventory source)")
        return self


class ServerPolicy(Strict):
    """Resource-aware scheduling limits for ONE server (all optional: unset means "no limit beyond the global settings")."""

    max_concurrent_backups: int | None = Field(default=None, ge=1, le=64)  # running backup jobs against this server
    max_concurrent_database_backups: int | None = Field(default=None, ge=1, le=64)  # PostgreSQL logical backups at the same time
    max_concurrent_transfers: int | None = Field(default=None, ge=1, le=64)
    max_per_instance: int = Field(default=1, ge=1, le=16)  # simultaneous dumps inside one PostgreSQL instance (default: sequential)
    min_free_disk_percent: float | None = Field(default=None, ge=0, le=95)  # free space required on the staging filesystem of the server
    max_transfer_bandwidth_mbps: float | None = Field(default=None, gt=0, le=100000)
    defer_on_high_load: bool = False
    load_threshold: float | None = Field(default=None, gt=0, le=1000)  # 1-minute load average per CPU above which a backup is deferred
    max_deferral_minutes: int = Field(default=120, ge=1, le=7 * 24 * 60)  # after this the backup runs anyway (never starved)
    window_start: str | None = Field(default=None, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")  # backups only start inside this window
    window_end: str | None = Field(default=None, pattern=r"^([01][0-9]|2[0-3]):[0-5][0-9]$")
    window_timezone: str | None = None
    jitter_seconds: int = Field(default=0, ge=0, le=3600)  # random delay added to scheduled starts
    priority: int = Field(default=0, ge=-10, le=10)  # higher runs first when several jobs wait

    @model_validator(mode="after")
    def _window(self) -> ServerPolicy:
        if bool(self.window_start) != bool(self.window_end):
            raise ValueError("window_start and window_end must be set together")
        if self.window_timezone:
            ZoneInfo(self.window_timezone)
        if self.defer_on_high_load and not self.load_threshold:
            raise ValueError("defer_on_high_load needs load_threshold")
        return self


class ScheduleConfig(Strict):
    enabled: bool = True
    # one or more daily wall-clock times (HH:MM) in `timezone`; the legacy single `time` key is still accepted on input
    times: list[str] = Field(default_factory=lambda: [get_settings().backup_schedule], min_length=1, max_length=24)  # BACKUP_SCHEDULE
    timezone: str = Field(default_factory=lambda: get_settings().timezone)  # APP_TIMEZONE
    misfire_policy: Literal["run_once", "skip"] = "run_once"

    @model_validator(mode="before")
    @classmethod
    def _legacy_time(cls, data: Any) -> Any:
        if isinstance(data, dict) and "time" in data:
            data = dict(data)
            legacy = data.pop("time")
            if "times" in data:
                raise ValueError("use either `time` or `times`, not both")
            data["times"] = [legacy]
        return data

    @field_validator("times")
    @classmethod
    def _t(cls, v: list[str]) -> list[str]:
        # normalise to zero-padded HH:MM, drop duplicates, keep chronological order
        return sorted({time.fromisoformat(t).strftime("%H:%M") for t in v})

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        ZoneInfo(v)
        return v


class VerificationConfig(Strict):
    checksum: Literal["sha256"] = "sha256"
    verify_file_count: bool = True
    verify_file_size: bool = True
    verify_archives: bool = True
    database_restore_test: bool = True  # also gated globally by RESTORE_TEST_ENABLED
    max_unstable_retries: int = Field(default=2, ge=0, le=10)
    fail_on_unstable: bool = False  # best_effort: unstable files -> COMPLETED_WITH_WARNINGS unless true


class RetentionConfig(Strict):
    hourly: int = Field(default=0, ge=0, le=24 * 31)  # newest snapshot of each of the last N hours that have one (multiple backups per day); 0 = off
    daily: int = Field(default_factory=lambda: get_settings().retention_daily, ge=0)  # BACKUP_RETENTION_*
    weekly: int = Field(default_factory=lambda: get_settings().retention_weekly, ge=0)
    monthly: int = Field(default_factory=lambda: get_settings().retention_monthly, ge=0)
    yearly: int = Field(default_factory=lambda: get_settings().retention_yearly, ge=0)


class ConsistencyConfig(Strict):
    mode: Literal["best_effort", "write_freeze", "filesystem_snapshot"] = "best_effort"
    # argv lists executed on the production host. Administrator-controlled; never set via unauthenticated paths.
    freeze_command: list[str] = []
    unfreeze_command: list[str] = []
    snapshot_command: list[str] = []
    snapshot_release_command: list[str] = []

    @model_validator(mode="after")
    def _chk(self) -> ConsistencyConfig:
        for cmd in (self.freeze_command, self.unfreeze_command, self.snapshot_command, self.snapshot_release_command):
            if cmd and not cmd[0].startswith("/"):
                raise ValueError("hook commands must use an absolute executable path")
        if self.mode == "write_freeze" and not (self.freeze_command and self.unfreeze_command):
            raise ValueError("write_freeze requires freeze_command and unfreeze_command")
        if self.mode == "filesystem_snapshot" and not self.snapshot_command:
            raise ValueError("filesystem_snapshot requires snapshot_command")
        return self


class ObjectivesConfig(Strict):
    """Recovery objectives. `rpo_hours` is the maximum acceptable age of the newest verified backup (default: the global
    freshness threshold); `rto_minutes` is the longest acceptable time to restore, compared with the measured restore test."""

    rpo_hours: int | None = Field(default=None, ge=1, le=24 * 365)
    rto_minutes: int | None = Field(default=None, ge=1, le=60 * 24 * 30)


class SourceConfig(Strict):
    id: str
    name: str
    enabled: bool = True
    ssh: SSHConfig
    postgresql: PostgresConfig | None = None
    directories: list[DirectoryConfig] = []
    docker: DockerConfig | None = None
    application: Annotated[GitLabConfig | PostgresLogicalConfig | ComposeConfigConfig | ExportImportConfig, Field(discriminator="type")] | None = None  # application-aware provider (mutually exclusive with the sections above)
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    verification: VerificationConfig = Field(default_factory=VerificationConfig)
    retention: RetentionConfig = Field(default_factory=RetentionConfig)
    consistency: ConsistencyConfig = Field(default_factory=ConsistencyConfig)
    objectives: ObjectivesConfig = Field(default_factory=ObjectivesConfig)

    @field_validator("id")
    @classmethod
    def _id(cls, v: str) -> str:
        if not ID_RE.match(v):
            raise ValueError("id must match [a-z0-9][a-z0-9_-]*")
        return v

    @model_validator(mode="after")
    def _chk(self) -> SourceConfig:
        names = [d.name for d in self.directories]
        if len(set(names)) != len(names):
            raise ValueError("duplicate directory names")
        if self.ssh.mode == "read_only_export" and (self.application is None or self.application.type != "export_import"):
            raise ValueError("ssh.mode read_only_export is only valid with an export_import application (no remote command may be needed)")
        if self.application is not None and self.application.type == "export_import" and self.ssh.mode != "read_only_export":
            raise ValueError("an export_import source must use ssh.mode read_only_export")
        if self.application is not None:
            if self.postgresql is not None or self.directories or self.docker is not None:
                raise ValueError("an application source cannot also define postgresql, directories or docker sections; create a separate source")
        elif self.postgresql is None and not self.directories and self.docker is None:
            raise ValueError("a source needs at least one database, directory or docker section")
        if self.postgresql:
            for db in self.postgresql.databases:
                for ref in db.media_references:
                    if ref.directory not in names:
                        raise ValueError(f"media reference '{ref.name}' points at unknown directory '{ref.directory}'")
        return self

    def rpo_hours(self, default: int) -> int:
        return self.objectives.rpo_hours or default

    def enabled_databases(self) -> list[DatabaseConfig]:
        return [d for d in (self.postgresql.databases if self.postgresql else []) if d.enabled]

    @classmethod
    def from_stored(cls, raw: dict) -> SourceConfig:
        """Validate configuration read from the metadata DB (upgrades legacy fields first)."""
        return cls.model_validate(normalize_legacy(raw))


def normalize_legacy(raw: dict) -> dict:
    """Upgrade stored/imported configuration written by earlier versions (fields that were removed or renamed).
    Stored JSON in the metadata DB is validated on every job start, so removing a field must never break it."""
    raw = dict(raw)
    pg = raw.get("postgresql")
    if isinstance(pg, dict):
        raw["postgresql"] = {k: v for k, v in pg.items() if k != "sequential"}  # removed: dumps are always sequential
    dirs = raw.get("directories")
    if isinstance(dirs, list):
        raw["directories"] = [{**d, "symlinks": "skip"} if isinstance(d, dict) and d.get("symlinks") == "copy_safe" else d for d in dirs]  # removed: unsafe semantics
    return raw


class FileConfig(Strict):
    version: Literal[1] = 1
    sources: list[Annotated[SourceConfig, Field()]]


def load_config_file(path: Path) -> FileConfig:
    data = yaml.safe_load(path.read_text())
    if isinstance(data, dict) and isinstance(data.get("sources"), list):
        data["sources"] = [normalize_legacy(x) if isinstance(x, dict) else x for x in data["sources"]]
    return FileConfig.model_validate(data)

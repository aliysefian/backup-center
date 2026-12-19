"""Persistent entities. The job table doubles as the durable queue."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import JSON, BigInteger, Boolean, ForeignKey, Index, Integer, String, Text, UniqueConstraint, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .base import Base, UTCDateTime, new_id, utcnow

# job states ---------------------------------------------------------------------------------------
ACTIVE_STATES = (
    "QUEUED", "PREFLIGHT", "SOURCE_PREPARATION", "DATABASE_BACKUP", "FILE_TRANSFER",
    "CHECKSUM_VERIFICATION", "ARCHIVE_VERIFICATION", "RESTORE_TEST", "REPOSITORY_COMMIT", "RETRYING",
)  # fmt: skip
RUNNING_STATES = tuple(s for s in ACTIVE_STATES if s not in ("QUEUED", "RETRYING"))
TERMINAL_STATES = ("COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED", "CANCELLED", "QUARANTINED")
ALL_STATES = ACTIVE_STATES + TERMINAL_STATES + ("INTERRUPTED",)
PIPELINE_ORDER = ACTIVE_STATES[:9]  # QUEUED .. REPOSITORY_COMMIT

_active_sql = ",".join(f"'{s}'" for s in ACTIVE_STATES)
# read-only jobs that may run while a backup of the same source is active (they never modify anything)
NON_EXCLUSIVE_KINDS = ("connection_test", "app_discovery", "infra_discovery", "export_discovery")
_exempt_sql = ",".join(f"'{k}'" for k in NON_EXCLUSIVE_KINDS)


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    username: Mapped[str] = mapped_column(String(64), unique=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16))  # viewer | operator | admin
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class AuthSession(Base):
    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # sha256 of the cookie token
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    csrf_token: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    ip: Mapped[str | None] = mapped_column(String(64))


class LoginAttempt(Base):
    __tablename__ = "login_attempts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    key: Mapped[str] = mapped_column(String(160), index=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    success: Mapped[bool] = mapped_column(Boolean, default=False)


class Source(Base):
    __tablename__ = "sources"
    id: Mapped[str] = mapped_column(String(63), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_scheduled_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    health: Mapped[str] = mapped_column(String(16), default="unknown")  # ok | degraded | unreachable | unknown
    health_detail: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    health_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class SourceRevision(Base):
    __tablename__ = "source_revisions"
    source_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    revision: Mapped[int] = mapped_column(Integer, primary_key=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    created_by: Mapped[str | None] = mapped_column(String(64))


class Job(Base):
    __tablename__ = "jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(24), default="backup")  # backup|verify|restore_test|repository_check|export|retention
    source_id: Mapped[str] = mapped_column(String(63), index=True)
    trigger: Mapped[str] = mapped_column(String(16), default="manual")  # manual | scheduled | cli | retry | api
    state: Mapped[str] = mapped_column(String(32), default="QUEUED", index=True)
    config_revision: Mapped[int] = mapped_column(Integer, default=1)
    params: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    schedule_key: Mapped[str | None] = mapped_column(String(120), unique=True)
    requested_by: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    available_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    lease_owner: Mapped[str | None] = mapped_column(String(80))
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    retry_count: Mapped[int] = mapped_column(Integer, default=0)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)
    bytes_done: Mapped[int] = mapped_column(BigInteger, default=0)
    bytes_total: Mapped[int | None] = mapped_column(BigInteger)
    speed_bps: Mapped[float | None] = mapped_column()
    error: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    warnings: Mapped[list[str]] = mapped_column(JSON, default=list)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)  # integrity + restore summary
    stage_durations: Mapped[dict[str, float]] = mapped_column(JSON, default=dict)
    snapshot_id: Mapped[str | None] = mapped_column(String(36))
    report_path: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    integrity_status: Mapped[str] = mapped_column(String(16), default="pending")
    restore_status: Mapped[str] = mapped_column(String(16), default="pending")
    # resource-aware scheduling (migration 0009): the SSH endpoint the job talks to, and why/until when it was deferred
    server_key: Mapped[str | None] = mapped_column(String(300), index=True)
    deferred_until: Mapped[datetime | None] = mapped_column(UTCDateTime)
    deferral_reason: Mapped[str | None] = mapped_column(String(300))

    resources: Mapped[list[JobResource]] = relationship(back_populates="job", cascade="all, delete-orphan")

    __table_args__ = (
        # at most one active job per source: prevents overlapping jobs at the database level
        Index("uq_one_active_job_per_source", "source_id", unique=True,
              sqlite_where=text(f"state IN ({_active_sql}) AND kind NOT IN ({_exempt_sql})")),
        Index("ix_jobs_queue", "state", "available_at"),
    )  # fmt: skip


class JobTransition(Base):
    __tablename__ = "job_transitions"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String(36), index=True)
    from_state: Mapped[str | None] = mapped_column(String(32))
    to_state: Mapped[str] = mapped_column(String(32))
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    note: Mapped[str | None] = mapped_column(Text)


class JobResource(Base):
    __tablename__ = "job_resources"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(ForeignKey("jobs.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))  # database | globals | directory
    name: Mapped[str] = mapped_column(String(128))
    required: Mapped[bool] = mapped_column(Boolean, default=True)
    status: Mapped[str] = mapped_column(String(16), default="pending")  # pending|running|done|failed|skipped
    bytes_done: Mapped[int] = mapped_column(BigInteger, default=0)
    bytes_total: Mapped[int | None] = mapped_column(BigInteger)
    files_total: Mapped[int | None] = mapped_column(Integer)
    # verification matrix: passed|failed|pending|not_tested|not_applicable|warning
    transfer: Mapped[str] = mapped_column(String(16), default="pending")
    sha256: Mapped[str] = mapped_column(String(16), default="pending")
    archive: Mapped[str] = mapped_column(String(16), default="pending")
    restore: Mapped[str] = mapped_column(String(16), default="pending")
    application: Mapped[str] = mapped_column(String(16), default="pending")
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    job: Mapped[Job] = relationship(back_populates="resources")

    __table_args__ = (Index("uq_job_resource", "job_id", "kind", "name", unique=True),)


class JobEvent(Base):
    """Append-only log + progress events; `id` is the SSE event id used for replay."""

    __tablename__ = "job_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    job_id: Mapped[str] = mapped_column(String(36), index=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    level: Mapped[str] = mapped_column(String(8), default="INFO")
    kind: Mapped[str] = mapped_column(String(12), default="log")  # log | state | progress
    message: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class Snapshot(Base):
    __tablename__ = "snapshots"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_id: Mapped[str] = mapped_column(String(63), index=True)
    job_id: Mapped[str] = mapped_column(String(36), unique=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, index=True)
    storage_mode: Mapped[str] = mapped_column(String(12))
    restic_snapshot_id: Mapped[str | None] = mapped_column(String(80))
    verified_path: Mapped[str] = mapped_column(Text)  # relative to verified_dir
    logical_size: Mapped[int] = mapped_column(BigInteger, default=0)
    file_count: Mapped[int] = mapped_column(Integer, default=0)
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(24), default="verified")  # verified | verified_with_warnings | expired
    consistency_mode: Mapped[str] = mapped_column(String(24), default="best_effort")
    verification: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    manifest_sha256: Mapped[str | None] = mapped_column(String(64))
    config_revision: Mapped[int] = mapped_column(Integer, default=1)
    expired_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    # application-aware backups (migration 0008). Rows created before it keep UNKNOWN / NOT_VERIFIED and are never upgraded.
    consistency_class: Mapped[str] = mapped_column(String(24), default="UNKNOWN", server_default="UNKNOWN")
    verification_class: Mapped[str] = mapped_column(String(24), default="NOT_VERIFIED", server_default="NOT_VERIFIED")
    application: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class ApplicationExecution(Base):
    """Durable checkpoint of one application-aware backup (one per job). Holds the per-stage state that makes a retry, a worker
    restart or a lost SSH connection resume instead of regenerating the application backup."""

    __tablename__ = "application_executions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)  # == jobs.id: a job attempt chain is one execution
    job_id: Mapped[str] = mapped_column(String(36), unique=True)
    source_id: Mapped[str] = mapped_column(String(63), index=True)
    provider: Mapped[str] = mapped_column(String(24))
    status: Mapped[str] = mapped_column(String(16), default="running")  # running | completed | failed | cancelled
    stages: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # name -> {status, attempts, reused, error, ...}
    remote: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # remote execution handle (dir, pid file, artifact path, ...)
    artifacts: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    info: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # discovery / version / coverage facts
    remote_cleaned: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class InfraServer(Base):
    """A registered server. Credentials are NOT stored here: `connection_source_id` names the source whose SSH settings are used."""

    __tablename__ = "infra_servers"
    id: Mapped[str] = mapped_column(String(63), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    connection_source_id: Mapped[str] = mapped_column(String(63))
    policy: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # resource-aware scheduling policy
    discovery: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # {"scheduled": bool, "interval_hours": int, "docker": {...}}
    last_discovery_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_discovery_status: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class InfraResource(Base):
    """Discovered infrastructure (compose project, service, container, volume, PostgreSQL instance, database). Never deleted when it
    disappears: it becomes `missing` and keeps its history."""

    __tablename__ = "infra_resources"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    server_id: Mapped[str] = mapped_column(String(63))
    key: Mapped[str] = mapped_column(String(400))  # stable identity, see services/infrastructure.py
    kind: Mapped[str] = mapped_column(String(24))
    parent_key: Mapped[str | None] = mapped_column(String(400))
    name: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(12), default="present", server_default="present")  # present | missing
    attrs: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    fingerprint: Mapped[str] = mapped_column(String(64), default="", server_default="")
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    changed_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    missing_since: Mapped[datetime | None] = mapped_column(UTCDateTime)
    excluded: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("0"))  # intentionally not backed up

    __table_args__ = (Index("uq_infra_resource_key", "server_id", "key", unique=True), Index("ix_infra_resources_kind", "server_id", "kind"))


class InfraDiscoveryRun(Base):
    __tablename__ = "infra_discovery_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    server_id: Mapped[str] = mapped_column(String(63))
    job_id: Mapped[str | None] = mapped_column(String(36))
    kind: Mapped[str] = mapped_column(String(16), default="docker")
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status: Mapped[str] = mapped_column(String(16), default="running")  # running | completed | failed
    summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_infra_discovery_runs_server", "server_id", "started_at"),)


class BackupGroup(Base):
    """A logical collection of EXISTING backup sources that together make an application recoverable. Orchestration and coverage only:
    no transactional consistency across components, and no retention of its own (each source keeps its own policy, so groups can never
    delete what another group still needs)."""

    __tablename__ = "backup_groups"
    id: Mapped[str] = mapped_column(String(63), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    server_id: Mapped[str | None] = mapped_column(String(63))
    compose_project: Mapped[str | None] = mapped_column(String(200))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    schedule: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # {"enabled": bool, "times": [...], "timezone": "...", "misfire_policy": ...}
    options: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # {"reuse_recent_minutes": int, "stop_on_required_failure": bool}
    next_run_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_scheduled_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class BackupGroupComponent(Base):
    __tablename__ = "backup_group_components"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    group_id: Mapped[str] = mapped_column(String(63), index=True)
    source_id: Mapped[str] = mapped_column(String(63))
    label: Mapped[str] = mapped_column(String(200), default="")
    role: Mapped[str] = mapped_column(String(24), default="other")  # database | files | compose_config | application | other
    required: Mapped[bool] = mapped_column(Boolean, default=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    depends_on: Mapped[list[str]] = mapped_column(JSON, default=list)  # component ids that must succeed first

    __table_args__ = (Index("uq_group_component_source", "group_id", "source_id", unique=True),)


class BackupGroupRun(Base):
    __tablename__ = "backup_group_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    group_id: Mapped[str] = mapped_column(String(63), index=True)
    trigger: Mapped[str] = mapped_column(String(16), default="manual")  # manual | scheduled | retry | api
    schedule_key: Mapped[str | None] = mapped_column(String(160), unique=True)
    retry_of: Mapped[str | None] = mapped_column(String(36))
    state: Mapped[str] = mapped_column(String(24), default="RUNNING")  # RUNNING | SUCCESSFUL | PARTIALLY_SUCCESSFUL | FAILED | CANCELLED
    components: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)  # component id -> {state, job_id, snapshot_id, error, reused, ...}
    requested_by: Mapped[str | None] = mapped_column(String(64))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    summary: Mapped[str | None] = mapped_column(Text)


class SnapshotFile(Base):
    __tablename__ = "snapshot_files"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("snapshots.id", ondelete="CASCADE"))
    path: Mapped[str] = mapped_column(Text)
    resource: Mapped[str] = mapped_column(String(128))
    size_bytes: Mapped[int] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64))
    __table_args__ = (Index("ix_snapfile_snap_path", "snapshot_id", "path"),)


class StorageRepository(Base):
    """Independent remote destination. Secrets stay in a private file, never in this table."""

    __tablename__ = "storage_repositories"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    name: Mapped[str] = mapped_column(String(120), unique=True)
    provider: Mapped[str] = mapped_column(String(16))  # aws | parspack | s3
    bucket: Mapped[str] = mapped_column(String(255))
    endpoint: Mapped[str | None] = mapped_column(String(512))
    region: Mapped[str | None] = mapped_column(String(120))
    prefix: Mapped[str] = mapped_column(String(200), default="backup-center")
    addressing_style: Mapped[str] = mapped_column(String(16), default="auto")
    storage_class: Mapped[str | None] = mapped_column(String(64))
    server_side_encryption: Mapped[str | None] = mapped_column(String(16))
    kms_key_id: Mapped[str | None] = mapped_column(String(512))
    replication_time_utc: Mapped[str | None] = mapped_column(String(5))
    min_retention_days: Mapped[int] = mapped_column(Integer, default=0)
    credentials_path: Mapped[str | None] = mapped_column(String(512))
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    require_immutability: Mapped[bool] = mapped_column(Boolean, default=False)
    assignments: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    capabilities: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    last_checked_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class ReplicationJob(Base):
    """Independent durable queue; never occupies a source's local backup slot."""

    __tablename__ = "replication_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    repository_id: Mapped[str] = mapped_column(ForeignKey("storage_repositories.id"), index=True)
    snapshot_id: Mapped[str] = mapped_column(ForeignKey("snapshots.id"), index=True)
    state: Mapped[str] = mapped_column(String(20), default="QUEUED")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    available_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    lease_owner: Mapped[str | None] = mapped_column(String(80))
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    bytes_done: Mapped[int] = mapped_column(BigInteger, default=0)
    bytes_total: Mapped[int] = mapped_column(BigInteger, default=0)
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    cancel_requested: Mapped[bool] = mapped_column(Boolean, default=False)

    __table_args__ = (Index("uq_replication_repo_snapshot", "repository_id", "snapshot_id", unique=True),
                      Index("ix_replication_queue", "state", "available_at"))


class CloudRecoveryJob(Base):
    __tablename__ = "cloud_recovery_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    repository_id: Mapped[str] = mapped_column(ForeignKey("storage_repositories.id"), index=True)
    snapshot_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(16), default="RECOVER")  # RECOVER | VERIFY
    state: Mapped[str] = mapped_column(String(20), default="QUEUED")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    lease_owner: Mapped[str | None] = mapped_column(String(80))
    lease_expires_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    error: Mapped[str | None] = mapped_column(Text)
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON)

    __table_args__ = (Index("ix_cloud_recovery_queue", "state", "created_at"),)


class RemoteRecoveryPoint(Base):
    """Catalog reconstructed from authenticated remote completion markers."""

    __tablename__ = "remote_recovery_points"
    repository_id: Mapped[str] = mapped_column(ForeignKey("storage_repositories.id"), primary_key=True)
    snapshot_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    marker: Mapped[dict[str, Any]] = mapped_column(JSON)
    imported_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Verification(Base):
    """Result of a (re-)verification run against a stored snapshot or repository."""

    __tablename__ = "verifications"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    snapshot_id: Mapped[str | None] = mapped_column(String(36), index=True)
    source_id: Mapped[str] = mapped_column(String(63), index=True)
    job_id: Mapped[str | None] = mapped_column(String(36))
    kind: Mapped[str] = mapped_column(String(24))  # snapshot_sha256 | restore_test | repository_check
    level: Mapped[str] = mapped_column(String(24), default="full")  # repository: metadata|sampled|full
    status: Mapped[str] = mapped_column(String(16))
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    details: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)


class Heartbeat(Base):
    __tablename__ = "heartbeats"
    component: Mapped[str] = mapped_column(String(80), primary_key=True)
    at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    info: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class Lease(Base):
    __tablename__ = "leases"
    name: Mapped[str] = mapped_column(String(80), primary_key=True)
    owner: Mapped[str] = mapped_column(String(80))
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)


class AuditLog(Base):
    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    ts: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, index=True)
    actor: Mapped[str] = mapped_column(String(64))
    action: Mapped[str] = mapped_column(String(64), index=True)
    target: Mapped[str | None] = mapped_column(String(200))
    ip: Mapped[str | None] = mapped_column(String(64))
    correlation_id: Mapped[str | None] = mapped_column(String(64))
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class Setting(Base):
    __tablename__ = "settings"
    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[Any] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)


class AlertState(Base):
    """Notification de-duplication."""

    __tablename__ = "alert_state"
    dedup_key: Mapped[str] = mapped_column(String(200), primary_key=True)
    last_sent_at: Mapped[datetime] = mapped_column(UTCDateTime)  # last time the condition occurred
    first_seen_at: Mapped[datetime | None] = mapped_column(UTCDateTime)  # since when the alert has been active
    notified_at: Mapped[datetime | None] = mapped_column(UTCDateTime)  # last time a notification was actually dispatched (dedup window)
    count: Mapped[int] = mapped_column(Integer, default=1)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    severity: Mapped[str] = mapped_column(String(12), default="error")
    resolved_at: Mapped[datetime | None] = mapped_column(UTCDateTime)


class RecoveryRequest(Base):
    __tablename__ = "recovery_requests"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    job_id: Mapped[str | None] = mapped_column(String(36))
    snapshot_id: Mapped[str] = mapped_column(String(36))
    source_id: Mapped[str] = mapped_column(String(63))
    resources: Mapped[list[str]] = mapped_column(JSON)  # e.g. ["databases/bookdb.dump", "media/"]
    mode: Mapped[str] = mapped_column(String(24))  # export | restore_test | restore_db
    destination: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    requested_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    report: Mapped[dict[str, Any] | None] = mapped_column(JSON)


class ExportCatalog(Base):
    """One export published by a production server (Read-only Backup Export). Identity: (source, export id); the manifest checksum pins its content.
    This is the dedupe record only: an imported export is an ordinary snapshot in the one backup catalog (`snapshot_id`)."""

    __tablename__ = "export_catalog"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=new_id)
    source_id: Mapped[str] = mapped_column(String(63))
    export_source_id: Mapped[str] = mapped_column(String(63))
    export_id: Mapped[str] = mapped_column(String(40))
    server_id: Mapped[str] = mapped_column(String(63))
    provider: Mapped[str] = mapped_column(String(24))
    manifest_sha256: Mapped[str] = mapped_column(String(64))
    state: Mapped[str] = mapped_column(String(16), default="discovered")  # discovered | importing | imported | failed | expired | rejected | skipped
    completed_at: Mapped[datetime] = mapped_column(UTCDateTime)
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    artifact_count: Mapped[int] = mapped_column(Integer, default=0)
    first_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    last_seen_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    imported_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    snapshot_id: Mapped[str | None] = mapped_column(String(36))
    job_id: Mapped[str | None] = mapped_column(String(36))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error_code: Mapped[str | None] = mapped_column(String(40))
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (UniqueConstraint("source_id", "export_id", name="uq_export_catalog_source_export"), Index("ix_export_catalog_state", "source_id", "state"))


class ExportStatus(Base):
    """What a production server last REPORTED (status documents) and what Backup Center last OBSERVED (connection). Never treated as live health."""

    __tablename__ = "export_status"
    source_id: Mapped[str] = mapped_column(String(63), primary_key=True)
    last_connect_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    last_connect_ok: Mapped[bool | None] = mapped_column(Boolean)
    last_connect_error: Mapped[str | None] = mapped_column(String(300))
    host_key_state: Mapped[str] = mapped_column(String(16), default="unknown")  # unknown | ok | mismatch
    status_fetched_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    status_generated_at: Mapped[datetime | None] = mapped_column(UTCDateTime)
    inventory: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    schedules: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    health: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    migration: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow, onupdate=utcnow)

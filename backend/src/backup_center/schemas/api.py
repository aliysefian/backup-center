from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class Page[T](BaseModel):
    items: list[T]
    total: int
    page: int
    page_size: int


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ErrorBody(BaseModel):
    code: str
    message: str
    correlation_id: str
    details: Any | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class UserOut(ORM):
    id: str
    username: str
    role: str
    active: bool
    must_change_password: bool
    last_login_at: datetime | None = None


class MeOut(BaseModel):
    user: UserOut
    csrf_token: str


class ChangePasswordIn(BaseModel):
    current_password: str
    new_password: str = Field(min_length=12, max_length=256)


class UserCreate(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_.-]{3,64}$")
    password: str = Field(min_length=12, max_length=256)
    role: str = Field(pattern="^(viewer|operator|admin)$")


class UserPatch(BaseModel):
    role: str | None = Field(None, pattern="^(viewer|operator|admin)$")
    active: bool | None = None
    password: str | None = Field(None, min_length=12, max_length=256)


class ResourceOut(ORM):
    kind: str
    name: str
    required: bool
    status: str
    bytes_done: int
    bytes_total: int | None
    files_total: int | None
    transfer: str
    sha256: str
    archive: str
    restore: str
    application: str
    details: dict[str, Any]


class JobOut(ORM):
    id: str
    kind: str
    source_id: str
    trigger: str
    state: str
    created_at: datetime
    started_at: datetime | None
    finished_at: datetime | None
    attempt: int
    retry_count: int
    bytes_done: int
    bytes_total: int | None
    speed_bps: float | None
    size_bytes: int | None
    integrity_status: str
    restore_status: str
    snapshot_id: str | None
    error: dict[str, Any] | None
    warnings: list[str]
    cancel_requested: bool
    requested_by: str | None = None
    params: dict[str, Any] = {}
    deferral_reason: str | None = None
    deferred_until: datetime | None = None
    server_key: str | None = None


class JobDetail(JobOut):
    config_revision: int
    stage_durations: dict[str, float]
    result: dict[str, Any] | None
    report_path: str | None
    available_at: datetime
    resources: list[ResourceOut]
    transitions: list[dict[str, Any]]
    elapsed_seconds: float | None
    eta_seconds: float | None


class SnapshotOut(ORM):
    id: str
    source_id: str
    job_id: str
    created_at: datetime
    storage_mode: str
    restic_snapshot_id: str | None
    verified_path: str
    logical_size: int
    file_count: int
    pinned: bool
    status: str
    consistency_mode: str
    verification: dict[str, Any]
    consistency_class: str = "UNKNOWN"
    verification_class: str = "NOT_VERIFIED"
    application: dict[str, Any] | None = None


class SourceIn(BaseModel):
    config: dict[str, Any]
    private_key: str | None = Field(None, description="write-only; PEM/OpenSSH private key")
    known_hosts: str | None = Field(None, description="write-only; known_hosts lines accepted after fingerprint confirmation")
    postgres_password: str | None = Field(None, description="write-only")


class SourceOut(BaseModel):
    id: str
    name: str
    enabled: bool
    revision: int
    config: dict[str, Any]
    health: str
    health_detail: dict[str, Any] | None
    health_checked_at: datetime | None
    next_run_at: datetime | None
    last_verified_at: datetime | None
    secrets: dict[str, bool]


class RunIn(BaseModel):
    pass


class VerifyIn(BaseModel):
    restore_test: bool = False


class ExportIn(BaseModel):
    resources: list[str] = Field(default_factory=list, description="paths inside the snapshot; empty = entire snapshot")
    acknowledge_sensitive: bool = Field(False, description="required when the export includes secret-bearing files (application configuration archives)")


class RecoveryIn(BaseModel):
    snapshot_id: str
    resources: list[str] = Field(default_factory=list)
    mode: str = Field("export", pattern="^(export|restore_test|production_restore)$")
    confirm: str | None = None
    acknowledge_sensitive: bool = Field(False, description="required when an export includes secret-bearing files (application configuration archives)")


class RepoCheckIn(BaseModel):
    source_id: str
    level: str = Field("metadata", pattern="^(metadata|sampled|full)$")


class RetentionApplyIn(BaseModel):
    source_id: str | None = None
    prune: bool = True
    confirm: bool = False


class SettingsPatch(BaseModel):
    defaults: dict[str, Any] | None = None

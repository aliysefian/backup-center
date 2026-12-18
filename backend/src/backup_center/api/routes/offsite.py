"""Repository configuration and independent replication operations."""

from __future__ import annotations

import json
import os
import re
import uuid
from datetime import timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...core.config import SourceConfig, get_settings
from ...core.db import get_session
from ...core.paths import UnsafePathError, safe_join
from ...models import CloudRecoveryJob, RemoteRecoveryPoint, ReplicationJob, Snapshot, Source, StorageRepository
from ...models.base import new_id, utcnow
from ...security import auth
from ...services import offsite
from ...storage.s3 import S3StorageProvider, endpoint_url
from ..deps import paginate

router = APIRouter(prefix="/offsite", tags=["offsite"])
DB = Annotated[Session, Depends(get_session)]


class RepositoryInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=120)
    recovery_repository_id: str | None = None
    provider: Literal["aws", "parspack", "s3"]
    bucket: str = Field(min_length=3, max_length=255, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]+[a-zA-Z0-9]$")
    endpoint: str | None = None
    region: str | None = Field(default=None, max_length=120)
    prefix: str = "backup-center"
    addressing_style: Literal["auto", "path", "virtual"] = "auto"
    storage_class: str | None = Field(default=None, max_length=64, pattern=r"^[A-Z0-9_]+$")
    server_side_encryption: Literal["AES256", "aws:kms"] | None = None
    kms_key_id: str | None = Field(default=None, max_length=512)
    replication_time_utc: str | None = Field(default=None, pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")
    min_retention_days: int = Field(default=0, ge=0, le=3650)
    enabled: bool = False
    require_immutability: bool = False
    assignments: dict[str, list[str]] = Field(default_factory=dict)
    access_key_id: str | None = Field(default=None, max_length=256)
    secret_access_key: str | None = Field(default=None, max_length=256)
    session_token: str | None = Field(default=None, max_length=4096)

    @model_validator(mode="after")
    def valid(self):  # noqa: ANN201
        if self.recovery_repository_id:
            try:
                uuid.UUID(self.recovery_repository_id)
            except ValueError as e:
                raise ValueError("recovery repository ID must be a UUID") from e
        if self.provider == "aws" and (self.endpoint or not self.region):
            raise ValueError("AWS requires a region and does not allow an endpoint override")
        if self.provider != "aws" and (not self.endpoint or not self.region):
            raise ValueError("S3-compatible repositories require the endpoint and signing region supplied by the provider")
        if bool(self.access_key_id) != bool(self.secret_access_key):
            raise ValueError("access and secret keys must be provided together")
        if self.provider != "aws" and not self.access_key_id:
            raise ValueError("S3-compatible repositories require explicit credentials")
        if self.kms_key_id and self.server_side_encryption != "aws:kms":
            raise ValueError("KMS key ID requires aws:kms server-side encryption")
        if self.provider != "aws" and (self.server_side_encryption == "aws:kms" or self.kms_key_id):
            raise ValueError("AWS KMS is only available in the AWS profile")
        if self.min_retention_days and not self.require_immutability:
            raise ValueError("minimum immutable retention requires verified Object Lock")
        if self.enabled and not self.assignments:
            raise ValueError("assign at least one source before enabling replication")
        if any(not names or len(names) != len(set(names)) for names in self.assignments.values()):
            raise ValueError("source assignments must not be empty or duplicated")
        return self


class RepositoryPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = None
    bucket: str | None = Field(default=None, min_length=3, max_length=255, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9._-]+[a-zA-Z0-9]$")
    endpoint: str | None = None
    region: str | None = Field(default=None, min_length=1, max_length=120)
    prefix: str | None = None
    addressing_style: Literal["auto", "path", "virtual"] | None = None
    storage_class: str | None = Field(default=None, max_length=64, pattern=r"^[A-Z0-9_]*$")
    server_side_encryption: Literal["AES256", "aws:kms", ""] | None = None
    kms_key_id: str | None = Field(default=None, max_length=512)
    enabled: bool | None = None
    assignments: dict[str, list[str]] | None = None
    require_immutability: bool | None = None
    replication_time_utc: str | None = Field(default=None, pattern=r"^(?:(?:[01][0-9]|2[0-3]):[0-5][0-9])?$")
    min_retention_days: int | None = Field(default=None, ge=0, le=3650)
    access_key_id: str | None = None
    secret_access_key: str | None = None
    session_token: str | None = None


def _validate_assignments(s: Session, assignments: dict[str, list[str]]) -> None:
    for source_id, names in assignments.items():
        src = s.get(Source, source_id)
        if not src:
            raise HTTPException(422, f"unknown source: {source_id}")
        cfg = SourceConfig.from_stored(src.config)
        allowed = {d.name for d in cfg.directories} | {d.name for d in (cfg.postgresql.databases if cfg.postgresql else [])}
        if cfg.postgresql and cfg.postgresql.backup_globals:
            allowed.add("globals")
        if cfg.application:  # artifact names of the application provider
            allowed |= {"gitlab-backup.tar", "gitlab-config.tar", "container-inspect.json", "host-files.tar"}
        if not names or any(name != "*" and name not in allowed for name in names):
            raise HTTPException(422, f"invalid resource assignment for {source_id}")


def _credentials(repo_id: str, access: str, secret: str, token: str | None) -> str:
    target = get_settings().data_dir / "secrets" / "_offsite"
    target.mkdir(mode=0o700, parents=True, exist_ok=True)
    target.chmod(0o700)
    dest = target / f"{repo_id}.json"
    tmp = target / f".{repo_id}.{new_id()}.tmp"
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
    fd = os.open(tmp, flags, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump({"access_key_id": access, "secret_access_key": secret, "session_token": token}, f)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, dest)
    finally:
        tmp.unlink(missing_ok=True)
    return str(dest)


def _view(repo: StorageRepository) -> dict:
    return {"id": repo.id, "name": repo.name, "provider": repo.provider, "bucket": repo.bucket,
            "endpoint": repo.endpoint, "region": repo.region, "prefix": repo.prefix,
            "addressing_style": repo.addressing_style, "storage_class": repo.storage_class,
            "server_side_encryption": repo.server_side_encryption, "kms_key_id": repo.kms_key_id,
            "replication_time_utc": repo.replication_time_utc, "min_retention_days": repo.min_retention_days, "enabled": repo.enabled,
            "require_immutability": repo.require_immutability, "assignments": repo.assignments,
            "capabilities": repo.capabilities or {}, "last_checked_at": repo.last_checked_at,
            "credentials_present": bool(repo.credentials_path), "created_at": repo.created_at}


def _job(job: ReplicationJob) -> dict:
    return {"id": job.id, "repository_id": job.repository_id, "snapshot_id": job.snapshot_id, "state": job.state,
            "created_at": job.created_at, "started_at": job.started_at, "finished_at": job.finished_at,
            "bytes_done": job.bytes_done, "bytes_total": job.bytes_total, "attempts": job.attempts,
            "error": job.error, "result": job.result}


@router.get("/repositories")
def list_repositories(s: DB, p: auth.Viewer) -> list[dict]:
    return [_view(r) for r in s.scalars(select(StorageRepository).order_by(StorageRepository.name))]


@router.post("/repositories", status_code=201)
def add_repository(body: RepositoryInput, request: Request, s: DB, p: auth.Admin) -> dict:
    if s.scalar(select(StorageRepository.id).where(StorageRepository.name == body.name)) or (body.recovery_repository_id and s.get(StorageRepository, body.recovery_repository_id)):
        raise HTTPException(409, "repository name or recovery ID already exists")
    if body.provider != "aws":
        try:
            endpoint_url(body.endpoint, get_settings().s3_allowed_endpoints)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    if not re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", body.prefix) or any(x in ("", ".", "..") for x in body.prefix.strip("/").split("/")):
        raise HTTPException(422, "invalid object prefix")
    _validate_assignments(s, body.assignments)
    repo = StorageRepository(id=body.recovery_repository_id or new_id(), name=body.name, provider=body.provider, bucket=body.bucket,
        endpoint=body.endpoint, region=body.region, prefix=body.prefix.strip("/"), addressing_style=body.addressing_style,
        storage_class=body.storage_class, server_side_encryption=body.server_side_encryption, kms_key_id=body.kms_key_id,
        replication_time_utc=body.replication_time_utc, min_retention_days=body.min_retention_days,
        enabled=body.enabled, require_immutability=body.require_immutability, assignments=body.assignments)
    if body.access_key_id and body.secret_access_key:
        repo.credentials_path = _credentials(repo.id, body.access_key_id, body.secret_access_key, body.session_token)
    s.add(repo)
    auth.audit(s, p.name, "offsite.repository.create", repo.id, {"provider": repo.provider}, auth.client_ip(request))
    return _view(repo)


# Where recovery points live; changing these once data was uploaded would orphan them.
LOCATION_FIELDS = ("bucket", "endpoint", "prefix")


def _holds_data(s: Session, repo_id: str) -> bool:
    return bool(s.scalar(select(func.count()).select_from(RemoteRecoveryPoint).where(RemoteRecoveryPoint.repository_id == repo_id))
                or s.scalar(select(func.count()).select_from(ReplicationJob).where(ReplicationJob.repository_id == repo_id, ReplicationJob.bytes_done > 0)))


@router.patch("/repositories/{repo_id}")
def edit_repository(repo_id: str, body: RepositoryPatch, request: Request, s: DB, p: auth.Admin) -> dict:
    repo = s.get(StorageRepository, repo_id)
    if not repo:
        raise HTTPException(404, "repository not found")
    changes = body.model_dump(exclude_unset=True)
    moved = [f for f in LOCATION_FIELDS if f in changes and changes[f] != getattr(repo, f)]
    if moved and _holds_data(s, repo.id):
        raise HTTPException(409, f"{', '.join(moved)} cannot change: this repository already holds uploaded recovery points. Add a new repository instead")
    if changes.get("endpoint") and repo.provider != "aws":
        try:
            endpoint_url(changes["endpoint"], get_settings().s3_allowed_endpoints)
        except ValueError as e:
            raise HTTPException(422, str(e)) from e
    if repo.provider == "aws" and changes.get("endpoint"):
        raise HTTPException(422, "AWS does not allow an endpoint override")
    if "prefix" in changes and (not changes["prefix"] or not re.fullmatch(r"[A-Za-z0-9_./-]{1,200}", changes["prefix"])
                                or any(x in ("", ".", "..") for x in changes["prefix"].strip("/").split("/"))):
        raise HTTPException(422, "invalid object prefix")
    if "prefix" in changes:
        changes["prefix"] = changes["prefix"].strip("/")
    if changes.get("server_side_encryption") == "":
        changes["server_side_encryption"] = None
    sse = changes["server_side_encryption"] if "server_side_encryption" in changes else repo.server_side_encryption
    kms = changes["kms_key_id"] if "kms_key_id" in changes else repo.kms_key_id
    if kms and sse != "aws:kms":
        raise HTTPException(422, "KMS key ID requires aws:kms server-side encryption")
    if repo.provider != "aws" and (sse == "aws:kms" or kms):
        raise HTTPException(422, "AWS KMS is only available in the AWS profile")
    if "assignments" in changes:
        _validate_assignments(s, changes["assignments"] or {})
    if changes.get("enabled") and not (changes.get("assignments", repo.assignments) or {}):
        raise HTTPException(422, "assign a source before enabling")
    if changes.get("min_retention_days", repo.min_retention_days) and not changes.get("require_immutability", repo.require_immutability):
        raise HTTPException(422, "minimum immutable retention requires verified Object Lock")
    access, secret, token = changes.pop("access_key_id", None), changes.pop("secret_access_key", None), changes.pop("session_token", None)
    if bool(access) != bool(secret):
        raise HTTPException(422, "access and secret keys must be provided together")
    if access and secret:
        repo.credentials_path = _credentials(repo.id, access, secret, token)
    for field, value in changes.items():
        if field == "replication_time_utc":
            repo.replication_time_utc = value or None
        elif field in ("storage_class", "server_side_encryption", "kms_key_id"):
            setattr(repo, field, value or None)
        elif value is not None:
            setattr(repo, field, value)
    if moved or "region" in changes:
        repo.capabilities, repo.last_checked_at = {}, None  # a different target: the old test result no longer applies
    auth.audit(s, p.name, "offsite.repository.update", repo.id, {"fields": sorted(changes), "credentials_changed": bool(access)}, auth.client_ip(request))
    return _view(repo)


@router.delete("/repositories/{repo_id}", status_code=204)
def delete_repository(repo_id: str, request: Request, s: DB, p: auth.Admin) -> None:
    repo = s.get(StorageRepository, repo_id)
    if not repo:
        raise HTTPException(404, "repository not found")
    if _holds_data(s, repo.id):
        raise HTTPException(409, "this repository holds uploaded recovery points; disable it instead of deleting it")
    busy = s.scalar(select(func.count()).select_from(ReplicationJob).where(ReplicationJob.repository_id == repo.id, ReplicationJob.state == "UPLOADING"))
    if busy:
        raise HTTPException(409, "a transfer is running; disable the repository and try again when it ends")
    for model in (ReplicationJob, CloudRecoveryJob, RemoteRecoveryPoint):
        for row in s.scalars(select(model).where(model.repository_id == repo.id)):
            s.delete(row)
    if repo.credentials_path:
        try:
            os.unlink(repo.credentials_path)
        except OSError:
            pass
    name = repo.name
    s.delete(repo)
    auth.audit(s, p.name, "offsite.repository.delete", repo_id, {"name": name}, auth.client_ip(request))


@router.post("/repositories/{repo_id}/test")
def test_repository(repo_id: str, request: Request, s: DB, p: auth.Admin) -> dict:
    repo = s.get(StorageRepository, repo_id)
    if not repo:
        raise HTTPException(404, "repository not found")
    try:
        capabilities = S3StorageProvider(repo, get_settings()).capabilities()
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"connection failed ({type(e).__name__})") from e
    repo.capabilities, repo.last_checked_at = capabilities, utcnow()
    auth.audit(s, p.name, "offsite.repository.test", repo.id, {"capabilities": capabilities}, auth.client_ip(request))
    return {"capabilities": capabilities, "connected": True}


@router.get("/repositories/{repo_id}/recovery-points")
def recovery_points(repo_id: str, s: DB, p: auth.Viewer) -> dict:
    repo = s.get(StorageRepository, repo_id)
    if not repo:
        raise HTTPException(404, "repository not found")
    try:
        points = offsite.remote_points(repo, get_settings())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"remote catalog unavailable ({type(e).__name__})") from e
    return {"items": points, "total": len(points)}


@router.post("/repositories/{repo_id}/import", status_code=202)
def import_remote_catalog(repo_id: str, request: Request, s: DB, p: auth.Admin) -> dict:
    repo = s.get(StorageRepository, repo_id)
    if not repo:
        raise HTTPException(404, "repository not found")
    try:
        points = offsite.remote_points(repo, get_settings())
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"remote catalog unavailable ({type(e).__name__})") from e
    imported = 0
    for point in points:
        if s.get(RemoteRecoveryPoint, (repo_id, point["snapshot_id"])):
            continue
        s.add(RemoteRecoveryPoint(repository_id=repo_id, snapshot_id=point["snapshot_id"], marker=point))
        imported += 1
    auth.audit(s, p.name, "offsite.catalog.import", repo_id, {"found": len(points), "imported": imported}, auth.client_ip(request))
    return {"found": len(points), "imported": imported}


@router.post("/repositories/{repo_id}/multipart-cleanup")
def cleanup_multipart(repo_id: str, request: Request, s: DB, p: auth.Admin, confirm: bool = False) -> dict:
    repo = s.get(StorageRepository, repo_id)
    if not repo:
        raise HTTPException(404, "repository not found")
    prefix = f"{repo.prefix.strip('/')}/repository-v1/installations/{offsite.installation_id(get_settings())}/backups/"
    if confirm and s.scalar(select(ReplicationJob.id).where(ReplicationJob.repository_id == repo_id, ReplicationJob.state.in_(("UPLOADING", "VERIFYING")))):
        raise HTTPException(409, "wait for active replication to finish before aborting multipart uploads")
    try:
        provider = S3StorageProvider(repo, get_settings())
        uploads = provider.stale_multipart(prefix, utcnow() - timedelta(days=2))
        if confirm:
            for upload in uploads:
                provider.abort_multipart(upload["key"], upload["upload_id"])
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"multipart inspection/cleanup failed ({type(e).__name__})") from e
    auth.audit(s, p.name, "offsite.multipart.cleanup", repo_id, {"count": len(uploads), "confirmed": confirm}, auth.client_ip(request))
    return {"count": len(uploads), "aborted": len(uploads) if confirm else 0, "prefix": prefix}


@router.get("/catalog")
def remote_catalog(s: DB, p: auth.Viewer) -> list[dict]:
    return [{"repository_id": row.repository_id, **row.marker} for row in s.scalars(select(RemoteRecoveryPoint).order_by(RemoteRecoveryPoint.imported_at.desc()).limit(500))]


@router.get("/jobs")
def list_jobs(s: DB, p: auth.Viewer, repository_id: str | None = None, snapshot_id: str | None = None,
              page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)) -> dict:
    stmt = select(ReplicationJob).order_by(ReplicationJob.created_at.desc())
    if repository_id:
        stmt = stmt.where(ReplicationJob.repository_id == repository_id)
    if snapshot_id:
        stmt = stmt.where(ReplicationJob.snapshot_id == snapshot_id)
    rows, total = paginate(s, stmt, page, page_size)
    return {"items": [_job(j) for j in rows], "total": total, "page": page, "page_size": page_size}


@router.get("/stats")
def repository_stats(s: DB, p: auth.Viewer) -> dict:
    result = {}
    now = utcnow()
    for repo in s.scalars(select(StorageRepository)):
        # replication lag: how long the oldest local snapshot that has no completed copy here has been waiting
        waiting_since = s.scalar(select(func.min(Snapshot.created_at)).join(ReplicationJob, ReplicationJob.snapshot_id == Snapshot.id).where(
            ReplicationJob.repository_id == repo.id, ReplicationJob.state.not_in(("COMPLETED", "CANCELLED")), Snapshot.status != "expired"))
        newest_copy = s.scalar(select(func.max(ReplicationJob.finished_at)).where(ReplicationJob.repository_id == repo.id, ReplicationJob.state == "COMPLETED"))
        result[repo.id] = {
            "lag_seconds": int((now - waiting_since).total_seconds()) if waiting_since else 0,
            "newest_copy_age_seconds": int((now - newest_copy).total_seconds()) if newest_copy else None,
            "pending": s.scalar(select(func.count(ReplicationJob.id)).where(ReplicationJob.repository_id == repo.id,
                ReplicationJob.state.in_(("QUEUED", "UPLOADING", "VERIFYING", "RETRY_WAIT")))) or 0,
            "failed": s.scalar(select(func.count(ReplicationJob.id)).where(ReplicationJob.repository_id == repo.id, ReplicationJob.state == "FAILED")) or 0,
            "completed": s.scalar(select(func.count(ReplicationJob.id)).where(ReplicationJob.repository_id == repo.id, ReplicationJob.state == "COMPLETED")) or 0,
            "logical_bytes": s.scalar(select(func.coalesce(func.sum(ReplicationJob.bytes_done), 0)).where(
                ReplicationJob.repository_id == repo.id, ReplicationJob.state == "COMPLETED")) or 0,
            "last_replication": s.scalar(select(func.max(ReplicationJob.finished_at)).where(
                ReplicationJob.repository_id == repo.id, ReplicationJob.state == "COMPLETED")),
            "last_verification": s.scalar(select(func.max(CloudRecoveryJob.finished_at)).where(
                CloudRecoveryJob.repository_id == repo.id, CloudRecoveryJob.kind == "VERIFY", CloudRecoveryJob.state == "COMPLETED")),
            "last_restore_test": s.scalar(select(func.max(CloudRecoveryJob.finished_at)).where(
                CloudRecoveryJob.repository_id == repo.id, CloudRecoveryJob.kind == "RECOVER", CloudRecoveryJob.state == "COMPLETED")),
        }
    return result


@router.post("/jobs/{job_id}/retry", status_code=202)
def retry_job(job_id: str, request: Request, s: DB, p: auth.Operator) -> dict:
    job = s.get(ReplicationJob, job_id)
    if not job:
        raise HTTPException(404, "replication job not found")
    if job.state not in ("FAILED", "CANCELLED"):
        raise HTTPException(409, "job is not failed or cancelled")
    job.state, job.available_at, job.attempts, job.cancel_requested = "QUEUED", utcnow(), 0, False
    job.error, job.finished_at = None, None
    auth.audit(s, p.name, "offsite.replication.retry", job_id, ip=auth.client_ip(request))
    return _job(job)


@router.post("/jobs/{job_id}/cancel")
def cancel_job(job_id: str, request: Request, s: DB, p: auth.Admin) -> dict:
    job = s.get(ReplicationJob, job_id)
    if not job:
        raise HTTPException(404, "replication job not found")
    if job.state == "COMPLETED":
        raise HTTPException(409, "cannot cancel a completed copy")
    job.cancel_requested = True
    if job.state in ("QUEUED", "RETRY_WAIT", "FAILED"):
        job.state, job.finished_at = "CANCELLED", utcnow()
    auth.audit(s, p.name, "offsite.replication.cancel", job_id, ip=auth.client_ip(request))
    return _job(job)


class BackfillInput(BaseModel):
    repository_id: str
    snapshot_ids: list[str] = Field(min_length=1, max_length=200)
    confirm: bool = False


@router.post("/backfill", status_code=202)
def backfill(body: BackfillInput, request: Request, s: DB, p: auth.Admin) -> dict:
    repo = s.get(StorageRepository, body.repository_id)
    if not repo or not repo.enabled:
        raise HTTPException(404, "enabled repository not found")
    snaps = s.scalars(select(Snapshot).where(Snapshot.id.in_(body.snapshot_ids), Snapshot.status != "expired")).all()
    if len(snaps) != len(set(body.snapshot_ids)):
        raise HTTPException(422, "some snapshots are unavailable")
    preview = {"count": len(snaps), "logical_bytes": sum(snap.logical_size for snap in snaps)}
    if not body.confirm:
        return {**preview, "queued": []}
    queued: list[str] = []
    for snap in snaps:
        if not (repo.assignments or {}).get(snap.source_id):
            continue
        existing = s.scalar(select(ReplicationJob.id).where(ReplicationJob.repository_id == repo.id, ReplicationJob.snapshot_id == snap.id))
        if not existing:
            job = ReplicationJob(id=new_id(), repository_id=repo.id, snapshot_id=snap.id,
                                 available_at=offsite.next_replication_at(repo), bytes_total=snap.logical_size)
            s.add(job)
            queued.append(job.id)
    auth.audit(s, p.name, "offsite.backfill", repo.id, {"queued": len(queued)}, auth.client_ip(request))
    return {**preview, "queued": queued}


class RecoverInput(BaseModel):
    repository_id: str
    snapshot_id: str


@router.post("/recovery", status_code=202)
def start_recovery(body: RecoverInput, request: Request, s: DB, p: auth.Operator) -> dict:
    repo = s.get(StorageRepository, body.repository_id)
    if not repo:
        raise HTTPException(404, "repository not found")
    try:
        available = any(point["snapshot_id"] == body.snapshot_id for point in offsite.remote_points(repo, get_settings()))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(502, f"remote catalog unavailable ({type(e).__name__})") from e
    if not available:
        raise HTTPException(404, "complete remote recovery point not found")
    job = CloudRecoveryJob(id=new_id(), repository_id=repo.id, snapshot_id=body.snapshot_id)
    s.add(job)
    auth.audit(s, p.name, "offsite.recovery.start", job.id, {"repository": repo.id, "snapshot": body.snapshot_id}, auth.client_ip(request))
    return {"id": job.id, "state": job.state, "snapshot_id": job.snapshot_id}


@router.post("/verification", status_code=202)
def start_remote_verification(body: RecoverInput, request: Request, s: DB, p: auth.Operator) -> dict:
    if not s.get(StorageRepository, body.repository_id):
        raise HTTPException(404, "repository not found")
    job = CloudRecoveryJob(id=new_id(), repository_id=body.repository_id, snapshot_id=body.snapshot_id, kind="VERIFY")
    s.add(job)
    auth.audit(s, p.name, "offsite.verification.start", job.id, {"repository": body.repository_id, "snapshot": body.snapshot_id}, auth.client_ip(request))
    return {"id": job.id, "state": job.state, "snapshot_id": job.snapshot_id, "kind": job.kind}


@router.get("/recovery")
def list_cloud_recovery(s: DB, p: auth.Viewer) -> list[dict]:
    return [{"id": j.id, "repository_id": j.repository_id, "snapshot_id": j.snapshot_id, "kind": j.kind, "state": j.state,
             "created_at": j.created_at, "finished_at": j.finished_at, "result": j.result, "error": j.error}
            for j in s.scalars(select(CloudRecoveryJob).order_by(CloudRecoveryJob.created_at.desc()).limit(100))]


@router.get("/recovery/{job_id}/files/{path:path}")
def download_recovered(job_id: str, path: str, s: DB, p: auth.Admin) -> FileResponse:
    job = s.get(CloudRecoveryJob, job_id)
    if not job or job.state != "COMPLETED":
        raise HTTPException(404, "completed recovery not found")
    base = get_settings().recovery_dir / job_id
    try:
        target = safe_join(base, path)
    except UnsafePathError as e:
        raise HTTPException(422, "invalid recovery path") from e
    if not target.is_file() or target.is_symlink():
        raise HTTPException(404, "file not found")
    return FileResponse(target, filename=target.name, headers={"X-Content-Type-Options": "nosniff"})

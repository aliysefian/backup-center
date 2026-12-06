"""Cloud-only recovery: a local catalog is not needed to find signed remote points."""

from __future__ import annotations

import hashlib
import json
import shutil
import tempfile
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult

from ..core.config import DatabaseConfig, Settings
from ..core.db import session_scope
from ..core.paths import safe_join
from ..models import CloudRecoveryJob, StorageRepository
from ..models.base import utcnow
from ..recovery.restore_test import run_restore_test
from ..storage.s3 import S3StorageProvider, decrypt_stream, object_root
from .offsite import offsite_key, remote_points


def claim(owner: str, st: Settings) -> str | None:
    with session_scope() as s:
        now = utcnow()
        s.execute(update(CloudRecoveryJob).where(CloudRecoveryJob.state == "RUNNING", CloudRecoveryJob.lease_expires_at < now)
            .values(state="QUEUED", lease_owner=None, lease_expires_at=None))
        for jid in s.scalars(select(CloudRecoveryJob.id).where(CloudRecoveryJob.state == "QUEUED").order_by(CloudRecoveryJob.created_at).limit(10)):
            result = s.execute(update(CloudRecoveryJob).where(CloudRecoveryJob.id == jid, CloudRecoveryJob.state == "QUEUED",
                CloudRecoveryJob.lease_owner.is_(None)).values(state="RUNNING", lease_owner=owner,
                lease_expires_at=now + timedelta(seconds=st.lease_seconds), started_at=now))
            if cast(CursorResult, result).rowcount:
                return jid
        return None


def heartbeat(job_id: str, owner: str, st: Settings) -> None:
    with session_scope() as s:
        job = s.get(CloudRecoveryJob, job_id)
        if job and job.lease_owner == owner and job.state == "RUNNING":
            job.lease_expires_at = utcnow() + timedelta(seconds=st.lease_seconds)


def finish(job_id: str, owner: str, result: dict | None = None, error: Exception | None = None) -> None:
    with session_scope() as s:
        job = s.get(CloudRecoveryJob, job_id)
        if not job or job.lease_owner != owner:
            return
        job.lease_owner, job.lease_expires_at = None, None
        if isinstance(error, InterruptedError):
            job.state, job.finished_at, job.error = "QUEUED", None, None
        else:
            job.finished_at = utcnow()
            job.state, job.result, job.error = ("COMPLETED", result, None) if result else ("FAILED", None, type(error).__name__ if error else "interrupted")
            if job.kind == "RECOVER":
                _record_drill(s, job)


def _record_drill(s, job: CloudRecoveryJob) -> None:  # noqa: ANN001
    """Every offsite recovery is a recovery drill: keep its outcome and duration as evidence (no schema change)."""
    from ..models import Snapshot, Verification

    source_id = (job.result or {}).get("source_id")
    if not source_id:
        snap = s.get(Snapshot, job.snapshot_id)
        source_id = snap.source_id if snap else None
    if not source_id:
        return
    tests = (job.result or {}).get("restore_tests") or []
    duration = (job.finished_at - job.started_at).total_seconds() if job.started_at and job.finished_at else None
    ok = job.state == "COMPLETED" and all(t.get("status", "passed") == "passed" for t in tests)
    s.add(Verification(snapshot_id=job.snapshot_id, source_id=source_id, job_id=None, kind="recovery_drill", status="passed" if ok else "failed",
                       started_at=job.started_at or job.created_at, finished_at=job.finished_at,
                       details={"repository_id": job.repository_id, "duration_s": duration, "databases_restored": len(tests), "error": job.error, "cloud_job_id": job.id}))


def recover(job_id: str, st: Settings, should_cancel: Callable[[], bool] = lambda: False) -> dict:
    with session_scope() as s:
        job = s.get(CloudRecoveryJob, job_id)
        if not job or job.state != "RUNNING":
            raise RuntimeError("recovery job is not running")
        repo = s.get(StorageRepository, job.repository_id)
        if not repo:
            raise ValueError("repository not found")
        snap_id = job.snapshot_id
        temporary = bool((job.result or {}).get("temporary"))
    point = next((p for p in remote_points(repo, st) if p["snapshot_id"] == snap_id), None)
    if point is None:
        raise ValueError("no complete, signed remote recovery point")
    provider = S3StorageProvider(repo, st)
    root = object_root(repo, point["installation_id"], snap_id)
    key = offsite_key(st)
    metadata = point.get("metadata") or {}
    with provider.get(f"{root}/manifest.json", metadata.get("manifest.json", {}).get("version_id")) as stream:
        manifest_bytes = stream.read(32 * 1024 * 1024 + 1)
    if len(manifest_bytes) > 32 * 1024 * 1024 or hashlib.sha256(manifest_bytes).hexdigest() != point["manifest_sha256"]:
        raise ValueError("remote manifest differs from signed completion")
    manifest = json.loads(manifest_bytes)
    if manifest.get("job_id") != point["job_id"] or manifest.get("source_id") != point["source_id"]:
        raise ValueError("remote manifest identity mismatch")
    with provider.get(f"{root}/manifest.sig", metadata.get("manifest.sig", {}).get("version_id")) as stream:
        signature = stream.read(1025)
    if len(signature) > 1024 or (point.get("manifest_signature_sha256") and
            hashlib.sha256(signature).hexdigest() != point["manifest_signature_sha256"]):
        raise ValueError("remote manifest signature mismatch")
    by_path = {f["path"]: f for f in manifest["files"]}
    if len(by_path) != len(manifest["files"]):
        raise ValueError("duplicate paths in remote manifest")
    scratch_root = st.recovery_dir / ".scratch"
    scratch_root.mkdir(mode=0o700, parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="cloud-", dir=scratch_root))
    destination = st.recovery_dir / job_id
    if destination.exists():
        shutil.rmtree(scratch)
        raise ValueError("recovery destination already exists; inspect it before retrying")
    try:
        for artifact in point["artifacts"]:
            if should_cancel():
                raise InterruptedError("recovery interrupted")
            path = artifact["path"]
            if path not in by_path or path.startswith("/") or "\\" in path or any(p in ("", ".", "..") for p in path.split("/")):
                raise ValueError("invalid remote artifact path")
            if artifact["sha256"] != by_path[path]["destination_sha256"] or artifact["size"] != by_path[path]["size_bytes"]:
                raise ValueError("artifact differs from signed manifest")
            object_key = f"{root}/artifacts/{path}.{artifact['upload_id']}.{artifact['attempt']}.bcenc"
            if artifact["key"] != object_key:
                raise ValueError("unexpected object key in remote catalog")
            dest = safe_join(scratch, path)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with provider.get(object_key, artifact.get("version_id")) as stream, dest.open("xb") as output:
                digest, encrypted_digest, count = decrypt_stream(stream, key, object_key, output.write, should_cancel)
            if digest != artifact["sha256"] or encrypted_digest != artifact["encrypted_sha256"] or count != artifact["size"]:
                raise ValueError("downloaded artifact failed checksum verification")
        (scratch / "manifest.json").write_bytes(manifest_bytes)
        (scratch / "manifest.sig").write_bytes(signature)
        restore_results = []
        for artifact in point["artifacts"]:
            if not artifact["path"].startswith("databases/") or not artifact["path"].endswith(".dump"):
                continue
            name = artifact["resource"]
            restored = run_restore_test(st, job_id, DatabaseConfig(name=name), safe_join(scratch, artifact["path"]), {}, {}, should_cancel=should_cancel)
            restore_results.append(restored)
        report = {"snapshot_id": snap_id, "repository_id": repo.id, "source_id": point["source_id"],
                  "files": len(point["artifacts"]), "verified_at": utcnow().isoformat(), "restore_tests": restore_results,
                  "destination": None if temporary else str(destination), "production_writes": False,
                  "temporary": temporary}
        if not temporary:
            (scratch / "RECOVERY-REPORT.json").write_text(json.dumps(report, indent=2))
            scratch.rename(destination)
        return report
    finally:
        if scratch.exists():
            shutil.rmtree(scratch)


def verify_remote(job_id: str, st: Settings, should_cancel: Callable[[], bool] = lambda: False) -> dict:
    """Re-read every encrypted object; the historical local snapshot is unnecessary."""
    with session_scope() as s:
        job = s.get(CloudRecoveryJob, job_id)
        if not job or job.state != "RUNNING" or job.kind != "VERIFY":
            raise RuntimeError("remote verification job is not running")
        repo = s.get(StorageRepository, job.repository_id)
        if not repo:
            raise ValueError("repository not found")
        snapshot_id = job.snapshot_id
    point = next((p for p in remote_points(repo, st) if p["snapshot_id"] == snapshot_id), None)
    if point is None:
        raise ValueError("remote recovery point is missing or incomplete")
    provider = S3StorageProvider(repo, st)
    root = object_root(repo, point["installation_id"], snapshot_id)
    key = offsite_key(st)
    checked = 0
    for artifact in point["artifacts"]:
        if should_cancel():
            raise InterruptedError("remote verification interrupted")
        object_key = f"{root}/artifacts/{artifact['path']}.{artifact['upload_id']}.{artifact['attempt']}.bcenc"
        if object_key != artifact["key"]:
            raise ValueError("invalid remote object key")
        with provider.get(object_key, artifact.get("version_id")) as body:
            digest, cipher_digest, count = decrypt_stream(body, key, object_key, cancel=should_cancel)
        if (digest, cipher_digest, count) != (artifact["sha256"], artifact["encrypted_sha256"], artifact["size"]):
            raise ValueError("remote artifact checksum mismatch")
        checked += count
    metadata = point.get("metadata") or {}
    with provider.get(f"{root}/manifest.json", metadata.get("manifest.json", {}).get("version_id")) as body:
        if hashlib.sha256(body.read(32 * 1024 * 1024 + 1)).hexdigest() != point["manifest_sha256"]:
            raise ValueError("remote manifest checksum mismatch")
    if point.get("manifest_signature_sha256"):
        with provider.get(f"{root}/manifest.sig", metadata.get("manifest.sig", {}).get("version_id")) as body:
            if hashlib.sha256(body.read(1025)).hexdigest() != point["manifest_signature_sha256"]:
                raise ValueError("remote manifest signature mismatch")
    return {"snapshot_id": snapshot_id, "repository_id": repo.id, "verified_at": utcnow().isoformat(),
            "artifacts": len(point["artifacts"]), "verified_bytes": checked, "immutable": point.get("immutable", False)}

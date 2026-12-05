"""Durable, independent cloud replication of verified snapshot files."""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import random
from collections.abc import Callable
from datetime import UTC, datetime, time, timedelta
from typing import cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.orm import Session

from ..core.config import Settings, get_settings
from ..core.db import session_scope
from ..models import ReplicationJob, Snapshot, StorageRepository
from ..models.base import new_id, utcnow
from ..services import snapshots as snapsvc
from ..storage.s3 import CHUNK, EncryptReader, S3StorageProvider, decrypt_stream, object_root
from ..verification import manifest as mf


def installation_id(st: Settings) -> str:
    path = st.data_dir / "offsite_installation_id"
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    except FileExistsError:
        pass
    else:
        with os.fdopen(fd, "w") as f:
            f.write(new_id())
    return path.read_text().strip()


def offsite_key(st: Settings) -> bytes:
    key = bytes.fromhex(st.offsite_key_file.read_text().strip())
    if len(key) != 32:
        raise ValueError("offsite key must be 32 bytes; recover it from independent escrow")
    return key


def selected(repo: StorageRepository, source_id: str, resource: str) -> bool:
    names = (repo.assignments or {}).get(source_id, [])
    return "*" in names or resource in names


def next_replication_at(repo: StorageRepository, now: datetime | None = None) -> datetime:
    now = now or utcnow()
    if not repo.replication_time_utc:
        return now
    hour, minute = map(int, repo.replication_time_utc.split(":"))
    due = datetime.combine(now.date(), time(hour, minute), tzinfo=UTC)
    return due if due > now else due + timedelta(days=1)


def enqueue_snapshot(s: Session, snap: Snapshot) -> list[str]:
    """Idempotent; run after successful publication. Zero destinations is valid."""
    queued: list[str] = []
    for repo in s.scalars(select(StorageRepository).where(StorageRepository.enabled.is_(True))):
        if not (repo.assignments or {}).get(snap.source_id):
            continue
        if s.scalar(select(ReplicationJob.id).where(ReplicationJob.repository_id == repo.id, ReplicationJob.snapshot_id == snap.id)):
            continue
        job = ReplicationJob(id=new_id(), repository_id=repo.id, snapshot_id=snap.id,
                             available_at=next_replication_at(repo), bytes_total=snap.logical_size)
        s.add(job)
        queued.append(job.id)
    return queued


def claim(owner: str, st: Settings) -> str | None:
    with session_scope() as s:
        now = utcnow()
        s.execute(update(ReplicationJob).where(ReplicationJob.state.in_(("UPLOADING", "VERIFYING")),
            ReplicationJob.lease_expires_at < now).values(state="QUEUED", lease_owner=None, lease_expires_at=None))
        for jid in s.scalars(select(ReplicationJob.id).where(ReplicationJob.state.in_(("QUEUED", "RETRY_WAIT")),
                ReplicationJob.available_at <= now, ReplicationJob.cancel_requested.is_(False)).order_by(ReplicationJob.created_at).limit(10)):
            result = s.execute(update(ReplicationJob).where(ReplicationJob.id == jid,
                ReplicationJob.state.in_(("QUEUED", "RETRY_WAIT")), ReplicationJob.lease_owner.is_(None))
                .values(state="UPLOADING", lease_owner=owner, lease_expires_at=now + timedelta(seconds=st.lease_seconds),
                        started_at=now, bytes_done=0, attempts=ReplicationJob.attempts + 1))
            if cast(CursorResult, result).rowcount:
                return jid
        return None


def heartbeat(job_id: str, owner: str, st: Settings) -> bool:
    with session_scope() as s:
        j = s.get(ReplicationJob, job_id)
        if not j or j.lease_owner != owner or j.state not in ("UPLOADING", "VERIFYING"):
            return False
        j.lease_expires_at = utcnow() + timedelta(seconds=st.lease_seconds)
        return not j.cancel_requested


def _chunks(snap: Snapshot, path: str, st: Settings):  # noqa: ANN202
    if snap.storage_mode == "filesystem":
        from ..core.paths import safe_join

        with safe_join(snapsvc.snapshot_dir(st, snap), path).open("rb") as f:
            while part := f.read(CHUNK):
                yield part
    else:
        repo, base = snapsvc.restic_for(st, snap)
        yield from repo.dump_stream(snap.restic_snapshot_id or "", f"{base}/{path}")


def _signed_completion(data: dict, key: bytes) -> bytes:
    body = json.dumps(data, sort_keys=True, separators=(",", ":")).encode()
    return json.dumps({"data": data, "signature": hmac.new(key, body, hashlib.sha256).hexdigest()}, sort_keys=True).encode()


def _read_completion(body: bytes, key: bytes) -> dict:
    packet = json.loads(body)
    data = packet["data"]
    expected = hmac.new(key, json.dumps(data, sort_keys=True, separators=(",", ":")).encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(packet["signature"], expected) or data.get("version") != 1:
        raise ValueError("remote completion signature or version is invalid")
    return data


def _read_hash(stream) -> str:  # noqa: ANN001
    digest = hashlib.sha256()
    while part := stream.read(CHUNK):
        digest.update(part)
    return digest.hexdigest()


def _protected(info: dict, min_days: int = 0) -> bool:
    now = utcnow()
    threshold = now + timedelta(days=min_days, minutes=-5) if min_days else now
    return bool(info["lock_mode"] in ("GOVERNANCE", "COMPLIANCE") and info["retain_until"] and info["retain_until"] > threshold)


def inspect_point(provider: S3StorageProvider, repo: StorageRepository, data: dict, marker_key: str) -> dict:
    """Check every recovery-critical object without downloading its contents."""
    root = object_root(repo, data["installation_id"], data["snapshot_id"])
    if data["repository_id"] != repo.id or marker_key != f"{root}/complete.json":
        raise ValueError("remote recovery point identity mismatch")
    if not data.get("artifacts") or not isinstance(data["artifacts"], list):
        raise ValueError("remote recovery point has no artifacts")
    protected = bool(data.get("immutable"))
    for suffix in ("complete.json", "manifest.json", "manifest.sig"):
        meta = (data.get("metadata") or {}).get(suffix, {})
        info = provider.head(f"{root}/{suffix}", meta.get("version_id"))
        if meta.get("bytes") is not None and info["bytes"] != meta["bytes"]:
            raise ValueError("remote metadata size mismatch")
        protected = protected and _protected(info)
    for artifact in data["artifacts"]:
        path = artifact["path"]
        if path.startswith("/") or "\\" in path or any(p in ("", ".", "..") for p in path.split("/")):
            raise ValueError("invalid remote artifact path")
        key = f"{root}/artifacts/{path}.{artifact['upload_id']}.{artifact['attempt']}.bcenc"
        if artifact["key"] != key:
            raise ValueError("remote artifact identity mismatch")
        info = provider.head(key, artifact.get("version_id"))
        if info["bytes"] != artifact["size"] + 35:  # BCENC1 header, GCM nonce and tag
            raise ValueError("remote artifact size mismatch")
        protected = protected and _protected(info)
    return {**data, "immutable": protected, "protection_status": "verified" if protected else "unverified_or_expired"}


def remote_points(repo: StorageRepository, st: Settings) -> list[dict]:
    provider = S3StorageProvider(repo, st)
    key = offsite_key(st)
    points = []
    prefix = f"{repo.prefix.strip('/')}/repository-v1/installations/"
    for obj in provider.list(prefix):
        name = obj["Key"]
        if not name.endswith("/complete.json"):
            continue
        try:
            with provider.get(name) as stream:
                body = stream.read(8 * 1024 * 1024)
            if len(body) >= 8 * 1024 * 1024:
                continue
            data = _read_completion(body, key)
            points.append(inspect_point(provider, repo, data, name))
        except (ValueError, KeyError, TypeError, json.JSONDecodeError):
            continue  # never advertise a malformed or unsigned marker
        except Exception as e:
            from botocore.exceptions import ClientError

            if isinstance(e, ClientError) and str(e.response.get("Error", {}).get("Code")) in ("NoSuchKey", "404", "NotFound"):
                continue
            raise
    return sorted(points, key=lambda x: x["created_at"], reverse=True)


def _cancelled(job_id: str, owner: str) -> bool:
    with session_scope() as s:
        j = s.get(ReplicationJob, job_id)
        return not j or j.lease_owner != owner or j.cancel_requested


def replicate(job_id: str, owner: str, st: Settings | None = None, should_cancel: Callable[[], bool] = lambda: False) -> dict:
    st = st or get_settings()
    with session_scope() as s:
        j = s.get(ReplicationJob, job_id)
        if not j or j.lease_owner != owner:
            raise RuntimeError("replication lease lost")
        repo = s.get(StorageRepository, j.repository_id)
        snap = s.get(Snapshot, j.snapshot_id)
        if not repo or not repo.enabled or not snap or snap.status == "expired":
            raise ValueError("repository disabled or local snapshot unavailable")
        repo_id, snap_id, attempt = repo.id, snap.id, j.attempts
    provider = S3StorageProvider(repo, st)
    key = offsite_key(st)
    root = object_root(repo, installation_id(st), snap_id)
    complete_key = f"{root}/complete.json"
    try:
        with provider.get(complete_key) as obj:
            payload = obj.read(8 * 1024 * 1024 + 1)
            if len(payload) > 8 * 1024 * 1024:
                raise ValueError("remote completion marker exceeds size limit")
            completed = _read_completion(payload, key)
        if completed.get("snapshot_id") == snap_id and completed.get("repository_id") == repo_id:
            checked = inspect_point(provider, repo, completed, complete_key)
            if repo.require_immutability and not checked["immutable"]:
                raise ValueError("remote recovery point lacks verified retention")
            with session_scope() as s:
                current = s.get(ReplicationJob, job_id)
                if not current or current.lease_owner != owner or current.cancel_requested:
                    raise InterruptedError("replication lease lost")
                current.bytes_done = current.bytes_total = sum(artifact["size"] for artifact in checked["artifacts"])
            return checked
        raise ValueError("conflicting remote recovery point")
    except Exception as e:
        from botocore.exceptions import ClientError

        if not isinstance(e, ClientError) or str(e.response.get("Error", {}).get("Code")) not in ("NoSuchKey", "404", "NotFound"):
            raise

    capabilities = provider.capabilities()
    if repo.require_immutability and (capabilities["object_lock"] != "supported" or capabilities["versioning"] != "supported"):
        raise ValueError("required immutable retention cannot be verified for this repository")
    manifest, valid = mf.load_and_verify(snapsvc.snapshot_dir(st, snap))
    if not valid or manifest.get("job_id") != snap.job_id:
        raise ValueError("local snapshot manifest signature is invalid")
    files = [f for f in manifest["files"] if selected(repo, snap.source_id, f["resource"])]
    if not files:
        raise ValueError("assignment does not select any files in this snapshot")
    with session_scope() as s:
        running = s.get(ReplicationJob, job_id)
        if not running or running.lease_owner != owner:
            raise InterruptedError("replication lease lost")
        running.bytes_total = sum(f["size_bytes"] for f in files)
    artifacts: list[dict] = []
    for f in files:
        if should_cancel() or _cancelled(job_id, owner):
            raise InterruptedError("replication cancelled")
        path = f["path"]
        if path.startswith("/") or any(p in ("", ".", "..") for p in path.split("/")):
            raise ValueError("unsafe snapshot file path")
        object_key = f"{root}/artifacts/{path}.{job_id}.{attempt}.bcenc"
        reader = EncryptReader(_chunks(snap, path, st), key, object_key, lambda: should_cancel() or _cancelled(job_id, owner), st.offsite_max_bps)
        info = provider.upload(object_key, reader)
        expected = f.get("destination_sha256")
        if reader.plain_size != f["size_bytes"] or reader.plain_hash.hexdigest() != expected:
            raise ValueError("local artifact differs from signed manifest")
        if info["bytes"] != reader.cipher_size:
            raise ValueError("remote artifact size mismatch")
        with provider.get(object_key, info["version_id"]) as remote:
            plain_hash, cipher_hash, actual_size = decrypt_stream(remote, key, object_key)
        if plain_hash != expected or actual_size != f["size_bytes"] or cipher_hash != reader.cipher_hash.hexdigest():
            raise ValueError("remote artifact failed streaming read-back verification")
        if repo.require_immutability and not _protected(info, repo.min_retention_days):
            raise ValueError("remote artifact has no verified object retention")
        artifacts.append({"path": path, "resource": f["resource"], "size": actual_size, "sha256": plain_hash,
                          "encrypted_sha256": cipher_hash, "key": object_key, "version_id": info["version_id"],
                          "upload_id": job_id, "attempt": attempt,
                          "lock_mode": info["lock_mode"], "retain_until": info["retain_until"].isoformat() if info["retain_until"] else None})
        with session_scope() as s:
            current = s.get(ReplicationJob, job_id)
            if not current or current.lease_owner != owner:
                raise InterruptedError("replication lease lost")
            current.bytes_done += actual_size
    with session_scope() as s:
        j = s.get(ReplicationJob, job_id)
        if not j or j.lease_owner != owner or j.cancel_requested:
            raise InterruptedError("replication cancelled")
        j.state = "VERIFYING"
    local_dir = snapsvc.snapshot_dir(st, snap)
    manifest_bytes = (local_dir / "manifest.json").read_bytes()
    signature = (local_dir / "manifest.sig").read_bytes()
    metadata = {}
    for suffix, payload in (("manifest.json", manifest_bytes), ("manifest.sig", signature)):
        metadata_key = f"{root}/{suffix}"
        info = provider.put(metadata_key, payload)
        with provider.get(metadata_key, info["version_id"]) as stream:
            if _read_hash(stream) != hashlib.sha256(payload).hexdigest():
                raise ValueError("remote metadata read-back mismatch")
        if repo.require_immutability and not _protected(info, repo.min_retention_days):
            raise ValueError("remote metadata is not retention-protected")
        metadata[suffix] = {"version_id": info["version_id"], "bytes": len(payload)}
    if should_cancel() or _cancelled(job_id, owner):
        raise InterruptedError("replication lease lost before completing remote recovery point")
    # The complete marker is last. Never list uncommitted artifacts as recovery points.
    completed = {"version": 1, "installation_id": installation_id(st), "repository_id": repo_id, "snapshot_id": snap_id,
                 "source_id": snap.source_id, "job_id": snap.job_id, "created_at": snap.created_at.isoformat(),
                 "uploaded_at": utcnow().isoformat(), "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                 "manifest_signature_sha256": hashlib.sha256(signature).hexdigest(), "metadata": metadata,
                 "artifacts": artifacts, "immutable": repo.require_immutability}
    marker = _signed_completion(completed, key)
    info = provider.put(complete_key, marker)
    with provider.get(complete_key, info["version_id"]) as stream:
        if _read_completion(stream.read(8 * 1024 * 1024), key) != completed:
            raise ValueError("remote completion marker failed read-back")
    if repo.require_immutability and not _protected(info, repo.min_retention_days):
        raise ValueError("remote completion marker is not retention-protected")
    return completed


def finish(job_id: str, owner: str, result: dict | None = None, error: Exception | None = None, st: Settings | None = None) -> None:
    st = st or get_settings()
    with session_scope() as s:
        j = s.get(ReplicationJob, job_id)
        if not j or j.lease_owner != owner:
            return
        j.lease_owner, j.lease_expires_at = None, None
        if result is not None:
            j.state, j.result, j.error, j.finished_at = "COMPLETED", result, None, utcnow()
        elif j.cancel_requested:
            j.state, j.finished_at = "CANCELLED", utcnow()
        else:
            j.error = type(error).__name__ if error else "interrupted"  # never log provider exception text with secrets
            if j.attempts <= st.retry_attempts:
                j.state = "RETRY_WAIT"
                j.available_at = utcnow() + timedelta(seconds=min(st.retry_base_seconds * 2 ** (j.attempts - 1), 3600) * random.uniform(.8, 1.2))
            else:
                j.state, j.finished_at = "FAILED", utcnow()

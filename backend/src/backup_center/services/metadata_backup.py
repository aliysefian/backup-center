"""Encrypted online backups of the metadata database (users, sources, schedules, audit log, snapshot index).

The backup is taken with SQLite's online backup API (consistent while the API, worker and scheduler keep writing), checked
with `PRAGMA integrity_check`, encrypted with the offsite key (AES-256-GCM, same stream format as offsite artifacts) and
written atomically next to a small JSON sidecar. The feature is off unless BC_METADATA_BACKUP_DIR is set and the key is
readable; a missing key never stops the application. Nothing here ever writes to the live database file.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sqlite3
import tarfile
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ..core.config import Settings
from ..core.paths import is_within
from ..storage.s3 import CHUNK, EncryptReader, decrypt_stream

AAD = "backup-center-metadata-v1"
SECRETS_AAD = "backup-center-secrets-v1"
SECRETS_PREFIX = "secrets-"
SECRETS_SUFFIX = ".bcsec"
PREFIX = "metadata-"
SUFFIX = ".bcmeta"


class MetadataBackupError(Exception):
    pass


def _key(st: Settings) -> bytes:
    try:
        key = bytes.fromhex(st.offsite_key_file.read_text().strip())
    except (OSError, ValueError) as e:
        raise MetadataBackupError(f"encryption key unavailable ({st.offsite_key_file}): recover it from escrow") from e
    if len(key) != 32:
        raise MetadataBackupError("encryption key must be 32 bytes")
    return key


def _target(st: Settings) -> Path | None:
    d = st.metadata_backup_dir
    if d is None:
        return None
    if is_within(st.data_dir, d.resolve()) or is_within(d.resolve(), st.data_dir):
        raise MetadataBackupError("metadata backup directory must be outside the data directory (a backup next to the database is not a backup)")
    return d


def _integrity(path: Path) -> dict[str, Any]:
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        res = con.execute("PRAGMA integrity_check").fetchall()
        if res != [("ok",)]:
            raise MetadataBackupError(f"integrity_check failed: {res[:3]}")
        rev = con.execute("SELECT version_num FROM alembic_version").fetchone()
        counts = {}
        for table in ("users", "sources", "snapshots", "jobs", "audit_log"):
            try:
                counts[table] = con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608 - fixed names
            except sqlite3.OperationalError:
                counts[table] = None
        return {"schema_revision": rev[0] if rev else None, "counts": counts}
    finally:
        con.close()


def create(st: Settings, now: datetime | None = None) -> dict[str, Any]:
    """Take, verify, encrypt and store one backup. Returns the sidecar document."""
    target = _target(st)
    if target is None:
        raise MetadataBackupError("metadata backups are disabled (BC_METADATA_BACKUP_DIR is not set)")
    key = _key(st)
    target.mkdir(parents=True, exist_ok=True, mode=0o700)
    now = now or datetime.now(UTC)
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    final = target / f"{PREFIX}{stamp}{SUFFIX}"
    if final.exists():
        raise MetadataBackupError(f"{final.name} already exists")
    fd, plain_name = tempfile.mkstemp(prefix=".plain-", dir=target)  # mode 0600
    os.close(fd)
    plain = Path(plain_name)
    cipher_tmp = target / f".{final.name}.part"
    try:
        src = sqlite3.connect(f"file:{st.db_path}?mode=ro", uri=True, timeout=60)
        dst = sqlite3.connect(plain)
        try:
            src.backup(dst)  # consistent snapshot while other processes keep writing
            dst.execute("PRAGMA journal_mode=DELETE")  # the copy inherits WAL mode; fold it into one self-contained file
        finally:
            dst.close()
            src.close()
        info = _integrity(plain)

        def chunks():  # noqa: ANN202
            with plain.open("rb") as f:
                while part := f.read(CHUNK):
                    yield part

        reader = EncryptReader(chunks(), key, AAD)
        with cipher_tmp.open("wb") as out:
            os.fchmod(out.fileno(), 0o600)
            while part := reader.read(CHUNK):
                out.write(part)
            out.flush()
            os.fsync(out.fileno())
        os.replace(cipher_tmp, final)
        secrets_info = _archive_secrets(st, target, stamp, key)
        side = {
            "format": "bcmeta-1", "created_at": now.isoformat(), "file": final.name, "plain_sha256": reader.plain_hash.hexdigest(),
            "secrets_archive": secrets_info, "plain_bytes": reader.plain_size, "cipher_sha256": reader.cipher_hash.hexdigest(), "cipher_bytes": reader.cipher_size,
            "secret_files": sorted(p.name for p in st.secrets_dir.iterdir() if p.is_file()) if st.secrets_dir.is_dir() else [], **info,
        }
        (target / f"{final.name}.json").write_text(json.dumps(side, indent=1, sort_keys=True))
        _prune(target, st.metadata_backup_keep)
        return side
    finally:
        for leftover in (plain, Path(f"{plain}-wal"), Path(f"{plain}-shm"), Path(f"{plain}-journal"), cipher_tmp):
            leftover.unlink(missing_ok=True)  # never leave plaintext database content behind


def _write_encrypted(plain: Path, final: Path, key: bytes, aad: str) -> EncryptReader:
    def chunks():  # noqa: ANN202
        with plain.open("rb") as f:
            while part := f.read(CHUNK):
                yield part

    reader = EncryptReader(chunks(), key, aad)
    part_file = final.with_name(f".{final.name}.part")
    try:
        with part_file.open("wb") as out:
            os.fchmod(out.fileno(), 0o600)
            while part := reader.read(CHUNK):
                out.write(part)
            out.flush()
            os.fsync(out.fileno())
        os.replace(part_file, final)
    finally:
        part_file.unlink(missing_ok=True)
    return reader


def _archive_secrets(st: Settings, target: Path, stamp: str, key: bytes) -> dict[str, Any] | None:
    """Encrypted tar of data/secrets (uploaded SSH keys, notification and offsite credentials): without them a rebuilt host
    cannot reach the sources even when the metadata database is restored."""
    root = st.data_dir / "secrets"
    if not root.is_dir() or not any(p.is_file() for p in root.rglob("*")):
        return None
    fd, tar_name = tempfile.mkstemp(prefix=".secrets-", dir=target)
    os.close(fd)
    tar_path = Path(tar_name)
    final = target / f"{SECRETS_PREFIX}{stamp}{SECRETS_SUFFIX}"
    try:
        names = []
        with tarfile.open(tar_path, "w:gz") as tf:
            for p in sorted(root.rglob("*")):
                if p.is_symlink() or not p.is_file():
                    continue  # never follow links out of the secrets directory
                rel = p.relative_to(root).as_posix()
                tf.add(p, arcname=rel, recursive=False)
                names.append(rel)
        reader = _write_encrypted(tar_path, final, key, SECRETS_AAD)
        return {"file": final.name, "files": names, "plain_sha256": reader.plain_hash.hexdigest(), "cipher_bytes": reader.cipher_size}
    finally:
        tar_path.unlink(missing_ok=True)


def restore_secrets(st: Settings, source: Path, dest_dir: Path) -> dict[str, Any]:
    """Decrypt a secrets archive into a NEW directory (never an existing one). Only plain files with safe relative names are extracted."""
    if dest_dir.exists():
        raise MetadataBackupError(f"{dest_dir} already exists; restore into a new directory and move the files yourself")
    key = _key(st)
    fd, tar_name = tempfile.mkstemp(prefix=".secrets-restore-", dir=dest_dir.parent if dest_dir.parent.is_dir() else None)
    os.close(fd)
    tar_path = Path(tar_name)
    try:
        with source.open("rb") as body, tar_path.open("wb") as out:
            try:
                decrypt_stream(body, key, SECRETS_AAD, sink=out.write)
            except Exception as e:  # noqa: BLE001
                raise MetadataBackupError(f"cannot decrypt {source.name}: {type(e).__name__} (wrong key, or the file is corrupt)") from e
        dest_dir.mkdir(mode=0o700)
        count = 0
        try:
            with tarfile.open(tar_path, "r:gz") as tf:
                for m in tf.getmembers():
                    parts = Path(m.name).parts
                    if not m.isfile() or m.name.startswith("/") or ".." in parts or not parts:
                        raise MetadataBackupError(f"unsafe entry in archive: {m.name!r}")
                    target = dest_dir.joinpath(*parts)
                    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
                    fobj = tf.extractfile(m)
                    assert fobj is not None
                    fd2 = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
                    with os.fdopen(fd2, "wb") as w:
                        w.write(fobj.read())
                    count += 1
        except Exception:
            shutil.rmtree(dest_dir, ignore_errors=True)
            raise
        return {"restored_to": str(dest_dir), "files": count}
    finally:
        tar_path.unlink(missing_ok=True)


def _prune(target: Path, keep: int) -> None:
    files = sorted(target.glob(f"{PREFIX}*{SUFFIX}"))
    for old in files[:-keep] if keep > 0 else []:
        old.unlink(missing_ok=True)
        Path(f"{old}.json").unlink(missing_ok=True)
        stamp = old.name[len(PREFIX):-len(SUFFIX)]
        (target / f"{SECRETS_PREFIX}{stamp}{SECRETS_SUFFIX}").unlink(missing_ok=True)


def restore(st: Settings, source: Path, dest: Path) -> dict[str, Any]:
    """Decrypt and verify a backup into a NEW file. Refuses to touch an existing path, so the live database is never overwritten."""
    if dest.exists():
        raise MetadataBackupError(f"{dest} already exists; restore into a new path and swap it in yourself")
    key = _key(st)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.part")
    try:
        with source.open("rb") as body, tmp.open("wb") as out:
            os.fchmod(out.fileno(), 0o600)
            try:
                plain_sha, _cipher_sha, size = decrypt_stream(body, key, AAD, sink=out.write)
            except Exception as e:  # noqa: BLE001
                raise MetadataBackupError(f"cannot decrypt {source.name}: {type(e).__name__} (wrong key, or the file is corrupt)") from e
        side_path = Path(f"{source}.json")
        if side_path.exists():
            side = json.loads(side_path.read_text())
            if side.get("plain_sha256") != plain_sha:
                raise MetadataBackupError("decrypted content does not match the sidecar checksum")
        info = _integrity(tmp)
        os.replace(tmp, dest)
        return {"restored_to": str(dest), "bytes": size, "sha256": plain_sha, **info}
    finally:
        tmp.unlink(missing_ok=True)


def status(st: Settings, now: datetime | None = None) -> dict[str, Any]:
    """Escrow/age checklist for the UI, CLI and alerts. Never raises."""
    now = now or datetime.now(UTC)
    out: dict[str, Any] = {"enabled": st.metadata_backup_dir is not None, "interval_hours": st.metadata_backup_interval_hours,
                           "key_readable": False, "last_backup_at": None, "age_hours": None, "count": 0, "directory": str(st.metadata_backup_dir) if st.metadata_backup_dir else None}
    try:
        _key(st)
        out["key_readable"] = True
    except MetadataBackupError:
        pass
    d = st.metadata_backup_dir
    if d and d.is_dir():
        files = sorted(d.glob(f"{PREFIX}*{SUFFIX}"))
        out["count"] = len(files)
        if files:
            try:
                last = datetime.strptime(files[-1].name[len(PREFIX):-len(SUFFIX)], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)
                out["last_backup_at"] = last.isoformat()
                out["age_hours"] = round((now - last).total_seconds() / 3600, 1)
            except ValueError:
                pass
    return out


def due(st: Settings, now: datetime | None = None) -> bool:
    s = status(st, now)
    return bool(s["enabled"] and s["key_readable"] and (s["age_hours"] is None or s["age_hours"] >= st.metadata_backup_interval_hours))


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while part := f.read(CHUNK):
            h.update(part)
    return h.hexdigest()


def offsite_copy(st: Settings, side: dict[str, Any]) -> list[str]:
    """Upload the already-encrypted archives to every enabled offsite repository under `metadata-v1/`. Returns the repositories
    that failed (the caller alerts); one failing repository never blocks the others."""
    from sqlalchemy import select

    from ..core.db import session_scope
    from ..models import StorageRepository
    from ..storage.s3 import S3StorageProvider
    from .offsite import installation_id

    target = _target(st)
    assert target is not None
    names = [side["file"]] + ([side["secrets_archive"]["file"]] if side.get("secrets_archive") else [])
    failed: list[str] = []
    with session_scope() as s:
        repos = list(s.scalars(select(StorageRepository).where(StorageRepository.enabled.is_(True))))
        for r in repos:
            s.expunge(r)
    for repo in repos:
        try:
            provider = S3StorageProvider(repo, st)
            prefix = f"{repo.prefix.strip('/')}/metadata-v1/{installation_id(st)}"
            for name in names:
                data = (target / name).read_bytes()
                info = provider.put(f"{prefix}/{name}", data)
                if info["bytes"] != len(data):
                    raise MetadataBackupError(f"remote size mismatch for {name}")
        except Exception:  # noqa: BLE001
            failed.append(repo.name)
    return failed

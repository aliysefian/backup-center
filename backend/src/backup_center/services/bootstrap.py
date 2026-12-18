"""Initialisation: migrations, storage layout, initial administrator provisioning."""

from __future__ import annotations

import os
import secrets
from datetime import datetime
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import func, select

from ..core.config import Settings
from ..core.db import get_engine, session_scope
from ..models import User
from ..security import auth
from ..storage.layout import MARKER, required_dirs


def migrations_dir() -> Path:
    env = os.environ.get("BC_MIGRATIONS_DIR")
    if env:
        return Path(env)
    for parent in Path(__file__).resolve().parents:
        if (parent / "migrations" / "env.py").exists():
            return parent / "migrations"
    raise RuntimeError("migrations directory not found")


def run_migrations(st: Settings) -> None:
    st.data_dir.mkdir(parents=True, exist_ok=True)
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir()))
    cfg.set_main_option("sqlalchemy.url", st.db_url)
    command.upgrade(cfg, "head")
    get_engine().dispose()


def prepare_storage(st: Settings, create_markers: bool = False) -> list[str]:
    """Create missing directories (0700). Markers are only ever created by the operator via
    infrastructure/scripts/init-storage.sh: a container that auto-created them could not tell a real,
    mounted disk from an empty directory on the root filesystem."""
    notes = []
    for name, p in required_dirs(st).items():
        if name == "exports" and not p.exists():
            continue
        p.mkdir(parents=True, exist_ok=True)
        try:
            p.chmod(0o700)
        except PermissionError:
            notes.append(f"{p}: cannot chmod (owned by another user?)")
        m = p / MARKER
        if create_markers and not m.exists():
            m.write_text("backup-center storage marker - do not delete\n")
    return notes


def ensure_admin(st: Settings, username: str = "admin", password: str | None = None) -> str | None:
    """Create the first administrator if no user exists. Returns the generated password file path (if generated)."""
    with session_scope() as s:
        if (s.scalar(select(func.count()).select_from(User)) or 0) > 0:
            return None
        generated = password is None
        pw = password or secrets.token_urlsafe(18)
        s.add(User(username=username, password_hash=auth.hash_password(pw), role="admin", must_change_password=generated))
    if generated:
        f = st.data_dir / "initial_admin_password"
        fd = os.open(f, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            fh.write(f"username: {username}\npassword: {pw}\n(delete this file after the first login; the password must be changed at first login)\n")
        return str(f)
    return None


def rebuild_snapshot_index(st: Settings) -> dict:
    """Re-create `snapshots` / `snapshot_files` rows from verified/*/YYYY/MM/DD/*/manifest.json (+ manifest.sig).

    Only manifests whose HMAC signature verifies are imported. Job history, audit log and users are NOT recoverable
    from the storage tree (they live only in metadata.db)."""
    import json as _json

    from ..models import Snapshot, SnapshotFile
    from ..verification import manifest as mf

    found = imported = skipped = 0
    rejected: list[str] = []
    for mpath in sorted(st.verified_dir.glob("*/*/*/*/*/manifest.json")):
        found += 1
        d = mpath.parent
        data, ok = mf.load_and_verify(d)
        if not ok:
            rejected.append(f"{d}: manifest signature invalid or missing")
            continue
        rel = str(d.relative_to(st.verified_dir))
        info = _json.loads((d / "snapshot.json").read_text()) if (d / "snapshot.json").exists() else {}
        with session_scope() as s:
            if s.scalar(select(Snapshot.id).where(Snapshot.job_id == data["job_id"])):
                skipped += 1
                continue
            snap = Snapshot(
                source_id=data["source_id"], job_id=data["job_id"], created_at=datetime.fromisoformat(data["created_at"]), storage_mode=data.get("storage_mode", "filesystem"),
                restic_snapshot_id=info.get("restic_snapshot_id"), verified_path=rel, logical_size=sum(f["size_bytes"] for f in data["files"]), file_count=len(data["files"]),
                status="verified" if not data.get("warnings") else "verified_with_warnings", consistency_mode=data.get("consistency_mode", "best_effort"),
                verification=data.get("verification", {}), config_revision=data.get("config_revision", 1),
                consistency_class=data.get("consistency_class", "UNKNOWN"), verification_class=data.get("verification_class", "NOT_VERIFIED"), application=({"provider": data.get("provider"), "execution_id": data.get("execution_id"), **data["application"]} if data.get("application") else None),
            )  # fmt: skip
            s.add(snap)
            s.flush()
            s.bulk_insert_mappings(SnapshotFile, [{"snapshot_id": snap.id, "path": f["path"], "resource": f.get("resource", ""), "size_bytes": f["size_bytes"], "sha256": f.get("destination_sha256")} for f in data["files"]])  # type: ignore[arg-type]
            imported += 1
    return {"manifests_found": found, "imported": imported, "already_indexed": skipped, "rejected": rejected}

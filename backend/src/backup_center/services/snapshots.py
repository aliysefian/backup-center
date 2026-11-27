"""Access to stored snapshots (filesystem or restic), with strict path validation."""

from __future__ import annotations

import json
import shutil
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import Settings
from ..core.paths import safe_join
from ..models import Snapshot, SnapshotFile
from ..storage.restic import Restic
from ..verification import manifest as mf


def snapshot_dir(st: Settings, snap: Snapshot) -> Path:
    return safe_join(st.verified_dir, snap.verified_path)


def load_manifest(st: Settings, snap: Snapshot) -> tuple[dict, bool]:
    return mf.load_and_verify(snapshot_dir(st, snap))


def restic_for(st: Settings, snap: Snapshot) -> tuple[Restic, str]:
    info = json.loads((snapshot_dir(st, snap) / "snapshot.json").read_text())
    return Restic(Path(info["repository"]), st), info["base_path"]


def file_entry(s: Session, snap_id: str, path: str) -> SnapshotFile | None:
    return s.scalars(select(SnapshotFile).where(SnapshotFile.snapshot_id == snap_id, SnapshotFile.path == path)).first()


@contextmanager
def materialize(st: Settings, snap: Snapshot, include: list[str] | None = None, should_cancel=None) -> Iterator[Path]:  # noqa: ANN001
    """Yield a directory whose layout mirrors the snapshot (databases/, <dir>/ ...). For restic snapshots the
    requested paths are restored into a scratch dir that is removed afterwards."""
    if snap.storage_mode == "filesystem":
        yield snapshot_dir(st, snap)
        return
    repo, base = restic_for(st, snap)
    scratch_root = st.recovery_dir / ".scratch"
    scratch_root.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="snap-", dir=scratch_root))
    try:
        inc = [f"{base}/{i.strip('/')}" for i in include] if include else None
        repo.restore(snap.restic_snapshot_id or "", scratch, inc, should_cancel)
        yield scratch / base.lstrip("/")
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def open_file_stream(st: Settings, snap: Snapshot, rel: str) -> tuple[Iterator[bytes], int | None]:
    """Stream one file of a snapshot. `rel` must already have been validated against the snapshot's file table."""
    if snap.storage_mode == "filesystem":
        p = safe_join(snapshot_dir(st, snap), rel)

        def gen() -> Iterator[bytes]:
            with p.open("rb") as f:
                while chunk := f.read(1024 * 1024):
                    yield chunk

        return gen(), p.stat().st_size
    repo, base = restic_for(st, snap)
    return repo.dump_stream(snap.restic_snapshot_id or "", f"{base}/{rel}"), None

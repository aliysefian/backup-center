"""Storage layout, preflight checks (mounts, permissions, free space) and atomic publication."""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from ..core.config import Settings
from ..core.paths import same_filesystem

MARKER = ".backup-center-marker"


class StorageError(RuntimeError):
    pass


def required_dirs(s: Settings) -> dict[str, Path]:
    return {
        "data": s.data_dir, "staging": s.staging_dir, "verified": s.verified_dir, "quarantine": s.quarantine_dir,
        "repositories": s.repositories_dir, "recovery": s.recovery_dir, "exports": s.exports_dir, "logs": s.logs_dir,
    }  # fmt: skip


def check_storage(s: Settings, *, need_bytes: int = 0, writer: bool = True, check_space: bool = True) -> dict:
    """Fail safely if storage is missing, unmarked (= unmounted bind source), read-only, or too full."""
    problems: list[str] = []
    info: dict = {}
    for name, p in required_dirs(s).items():
        if name in ("exports",) and not p.exists():
            continue
        if not p.is_dir():
            problems.append(f"{name}: directory {p} is missing")
            continue
        if s.require_storage_markers and not (p / MARKER).exists():
            problems.append(f"{name}: marker {MARKER} missing in {p} (storage not initialised, or the host mount is not available)")
        if writer and not os.access(p, os.W_OK):
            problems.append(f"{name}: {p} is not writable")
    if problems:
        raise StorageError("; ".join(problems))
    st, vf = s.staging_dir, s.verified_dir
    if not same_filesystem(st, vf) and writer:
        problems.append("staging and verified directories are on different filesystems (atomic publication impossible)")
    usage = shutil.disk_usage(s.staging_dir)
    info.update(total=usage.total, free=usage.free, used=usage.used)
    min_free = max(s.min_free_bytes, int(usage.total * s.min_free_percent / 100))
    if check_space and usage.free < min_free + need_bytes:
        problems.append(f"insufficient free space: {usage.free} bytes free, need >= {min_free + need_bytes}")
    if problems:
        raise StorageError("; ".join(problems))
    return info


def verified_rel_path(source_id: str, created_at: datetime, job_id: str, tz: str) -> str:
    t = created_at.astimezone(ZoneInfo(tz))
    return f"{source_id}/{t:%Y}/{t:%m}/{t:%d}/{t:%H%M%S}-{job_id}"


def atomic_publish(src: Path, dest: Path) -> None:
    """Move a completed directory into place with a single rename (same filesystem enforced)."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        raise StorageError(f"destination already exists: {dest}")
    if not same_filesystem(src, dest.parent):
        raise StorageError("source and destination are on different filesystems")
    os.rename(src, dest)
    # persist the rename
    fd = os.open(dest.parent, os.O_DIRECTORY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@dataclass
class DirSize:
    logical: int  # sum of file sizes
    physical: int  # unique inodes, so hardlink farms are counted once


def dir_size(p: Path) -> DirSize:
    seen: set[tuple[int, int]] = set()
    logical = physical = 0
    for dirpath, _d, files in os.walk(p):
        for n in files:
            try:
                st = os.lstat(Path(dirpath) / n)
            except OSError:
                continue
            logical += st.st_size
            if (st.st_dev, st.st_ino) not in seen:
                seen.add((st.st_dev, st.st_ino))
                physical += st.st_size
    return DirSize(logical, physical)


def hardlink_copy(src: Path, dst: Path) -> None:
    """cp -al equivalent: cheap consistent copy of a mirror (files re-created by rsync break the link, so
    the copy is immune to later mirror updates)."""
    for dirpath, dirnames, filenames in os.walk(src):
        rel = Path(dirpath).relative_to(src)
        dirnames[:] = [d for d in dirnames if d != ".rsync-partial"]
        (dst / rel).mkdir(parents=True, exist_ok=True)
        shutil.copystat(dirpath, dst / rel)
        for n in filenames:
            sp = Path(dirpath) / n
            dp = dst / rel / n
            if sp.is_symlink():
                os.symlink(os.readlink(sp), dp)
            else:
                try:
                    os.link(sp, dp)
                except OSError:
                    shutil.copy2(sp, dp)

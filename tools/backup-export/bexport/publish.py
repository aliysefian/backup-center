"""Private staging and atomic publication.

Generation happens in `staging/<export_id>/` (0700, never inside the export tree). Publication is one `rename(2)` of the finished directory into
`exports/<provider>/<source>/<export_id>`: a reader sees the whole export or nothing. Staging and exports must be on the same filesystem; this is
checked, and publication fails closed if it is not.
"""

from __future__ import annotations

import errno
import os
import shutil
from pathlib import Path
from typing import Any

from . import manifest as mf
from . import perms
from .util import ExportError, atomic_write, write_json


def check_same_filesystem(a: Path, b: Path) -> None:
    if a.stat().st_dev != b.stat().st_dev:
        raise ExportError("publish_cross_device", f"{a} and {b} are on different filesystems: atomic publication is impossible")


def ensure_parents(export_root: Path, provider: str, source_id: str) -> Path:
    """Creates exports/<provider>/<source> with the strict permissions of the export tree (never the default umask: the probe and the publication both use this)."""
    parent = export_root / provider / source_id
    try:
        parent.mkdir(parents=True, exist_ok=True)
    except PermissionError as e:
        raise ExportError("publish_permission", f"cannot create {parent}: {e.strerror}") from e
    for d in (export_root, export_root / provider, parent):
        perms.apply(d, is_dir=True)
    return parent


def probe(export_root: Path, staging_root: Path, provider: str, source_id: str) -> dict[str, str]:
    """Tests publication in the CURRENT execution environment, before an expensive backup: creates a tiny directory in private staging and renames it
    into the export tree exactly as publish() will, then removes it. Comparing device ids is not enough (separate bind mounts, e.g. one systemd
    ReadWritePaths entry each, share a device but still make rename(2) fail with EXDEV), so the real operation is attempted.
    The probe directory is dot-prefixed and removed at once; an export listing never shows it."""
    name = f".probe-{os.getpid()}-{os.urandom(4).hex()}"
    try:
        staging_root.mkdir(parents=True, exist_ok=True)
        os.chmod(staging_root, 0o700)
        src = staging_root / name
        src.mkdir(mode=0o700)
    except PermissionError as e:
        raise ExportError("publish_permission", f"cannot create files in private staging {staging_root}: {e.strerror}") from e
    except OSError as e:
        raise ExportError("publish_probe_failed", f"private staging {staging_root} is not usable: {e.strerror}") from e
    parent = export_root / provider / source_id
    dest = parent / name
    try:
        (src / "x").write_text("probe")
        try:
            ensure_parents(export_root, provider, source_id)
            os.rename(src, dest)
        except PermissionError as e:
            raise ExportError("publish_permission", f"cannot publish into {parent}: {e.strerror}") from e
        except OSError as e:
            if e.errno == errno.EXDEV:
                raise ExportError("publish_cross_mount", f"{staging_root} and {export_root} are different mounts in this environment (EXDEV): `backup-export render-systemd` makes one shared parent writable, then `systemctl daemon-reload`") from e
            if e.errno in (errno.EROFS, errno.EACCES, errno.EPERM):
                raise ExportError("publish_permission", f"cannot publish into {parent}: {e.strerror}") from e
            raise ExportError("publish_probe_failed", f"publication test failed: {e.strerror}") from e
        return {"staging": str(staging_root), "exports": str(export_root), "result": "atomic rename works"}
    finally:
        shutil.rmtree(src, ignore_errors=True)
        shutil.rmtree(dest, ignore_errors=True)


def new_staging(staging_root: Path, export_id: str) -> Path:
    staging_root.mkdir(parents=True, exist_ok=True)
    os.chmod(staging_root, 0o700)
    d = staging_root / export_id
    d.mkdir(mode=0o700)
    return d


def _fsync_dir(p: Path) -> None:
    fd = os.open(p, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def publish(staging: Path, export_root: Path, provider: str, source_id: str, export_id: str, manifest: dict[str, Any]) -> Path:
    """Write manifest + checksums, normalise permissions, fsync, then rename into place. Never overwrites an existing export."""
    parent = export_root / provider / source_id
    ensure_parents(export_root, provider, source_id)
    dest = parent / export_id
    if dest.exists():
        raise ExportError("publish_exists", f"export {export_id} already exists: refusing to overwrite")
    check_same_filesystem(staging, parent)
    names = {a["name"] for a in manifest["artifacts"]}
    present = {p.name for p in staging.iterdir()}
    if missing := names - present:
        raise ExportError("artifact_missing", f"required artifacts missing from staging: {sorted(missing)}")
    for extra in present - names:
        (staging / extra).unlink() if (staging / extra).is_file() else shutil.rmtree(staging / extra)  # nothing unlisted is ever published
    write_json(staging / "manifest.json", manifest, 0o600)
    atomic_write(staging / "checksums.sha256", mf.checksums_text(manifest), 0o600)
    for p in staging.iterdir():
        perms.apply(p, is_dir=False)  # group-readable by the SFTP account only; no access for other local users
        with open(p, "rb") as f:
            os.fsync(f.fileno())
    perms.apply(staging, is_dir=True)
    _fsync_dir(staging)
    try:
        os.rename(staging, dest)  # the atomic step
    except OSError as e:
        if e.errno == errno.EXDEV:
            # same disk but another MOUNT (typically a systemd ReadWritePaths entry of its own): the rename cannot be atomic, so nothing is published
            raise ExportError("publish_cross_mount", "staging and the export tree are on different mounts (EXDEV): run `backup-export render-systemd` again, so the units make one shared parent writable, then `systemctl daemon-reload`") from e
        raise
    _fsync_dir(parent)
    return dest


def discard(staging: Path) -> None:
    shutil.rmtree(staging, ignore_errors=True)

"""Permissions of the export tree. The read-only SFTP account reads it through ITS GROUP, never through "other": no other local user, service or
container can read published dumps or secrets. When the group does not exist or the producer is not root (unit tests, a half-installed host) the
tree falls back to world-readable modes and `doctor` reports it as a failure."""

from __future__ import annotations

import grp
import os
from pathlib import Path

GROUP = "backup-export"
DIR_STRICT, FILE_STRICT = 0o750, 0o640
DIR_OPEN, FILE_OPEN = 0o755, 0o644


def group_gid(name: str = GROUP) -> int | None:
    try:
        return grp.getgrnam(name).gr_gid
    except KeyError:
        return None


def modes(name: str = GROUP) -> tuple[int, int, int | None]:
    """(directory mode, file mode, gid to chown to). Strict only when it can actually be applied."""
    gid = group_gid(name)
    if gid is not None and os.geteuid() == 0:
        return DIR_STRICT, FILE_STRICT, gid
    return DIR_OPEN, FILE_OPEN, None


def apply(path: Path, *, is_dir: bool, name: str = GROUP) -> None:
    dmode, fmode, gid = modes(name)
    if gid is not None:
        os.chown(path, 0, gid, follow_symlinks=False)
    os.chmod(path, dmode if is_dir else fmode)


def apply_tree(root: Path, name: str = GROUP) -> None:
    apply(root, is_dir=True, name=name)
    for dp, dns, fns in os.walk(root):
        for n in dns:
            apply(Path(dp) / n, is_dir=True, name=name)
        for n in fns:
            apply(Path(dp) / n, is_dir=False, name=name)

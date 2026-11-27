"""Path safety helpers: nothing that touches the filesystem may bypass these."""

from __future__ import annotations

import os
from pathlib import Path


class UnsafePathError(ValueError):
    pass


def safe_join(root: Path, rel: str) -> Path:
    """Join `rel` under `root`, rejecting traversal, absolute paths, NULs and symlink escapes."""
    if not rel or "\x00" in rel or rel.startswith("/") or "\\" in rel:
        raise UnsafePathError(f"unsafe relative path: {rel!r}")
    parts = rel.split("/")
    if any(p in ("..",) for p in parts):
        raise UnsafePathError(f"path traversal rejected: {rel!r}")
    root_r = root.resolve()
    cand = (root_r / rel).resolve()
    if cand != root_r and root_r not in cand.parents:
        raise UnsafePathError(f"path escapes root: {rel!r}")
    return cand


def is_within(root: Path, p: Path) -> bool:
    root_r = root.resolve()
    pr = p.resolve()
    return pr == root_r or root_r in pr.parents


def same_filesystem(a: Path, b: Path) -> bool:
    return os.stat(a).st_dev == os.stat(b).st_dev


def find_escaping_symlinks(root: Path) -> list[str]:
    """Return relative paths of symlinks under `root` whose target resolves outside `root`."""
    bad: list[str] = []
    root_r = root.resolve()
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        for n in dirnames + filenames:
            p = Path(dirpath) / n
            if p.is_symlink():
                tgt = p.resolve()
                if tgt != root_r and root_r not in tgt.parents:
                    bad.append(str(p.relative_to(root)))
    return bad

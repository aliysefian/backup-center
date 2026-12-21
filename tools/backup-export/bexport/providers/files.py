"""Approved files and directories to a tar.gz. Nothing outside the configured path is read.

Symbolic links are stored as links only when they resolve inside the approved path (others are skipped with a warning); devices, sockets and FIFOs are
skipped; an unreadable file fails the export (a silently incomplete backup is worse than a failed one). The result is a LIVE_FILE_COPY: it is
not application-consistent, and Docker volumes that hold an active database must use the PostgreSQL provider instead.
"""

from __future__ import annotations

import fnmatch
import os
import stat
import tarfile
from pathlib import Path

from ..manifest import Artifact
from ..util import ExportError
from . import Ctx, Result

CONSISTENCY = {"type": "LIVE_FILE_COPY", "atomic_snapshot": False, "guarantee": "Files were read while the application may have been writing. Not application-consistent."}  # fmt: skip


def generate_source(ctx: Ctx, f) -> Result:
    ctx.stage(3, f"Resolving the approved path {f.path}")
    root = Path(f.path)
    if root.is_symlink():
        raise ExportError("unsafe_source", f"{f.path} is a symbolic link: configure the real path")
    if not root.exists():
        raise ExportError("source_missing", f"{f.path} does not exist")
    real_root = root.resolve()
    name = f"{f.id}.tar.gz"
    part = ctx.staging / (name + ".partial")
    warnings: list[str] = []
    counts = {"files": 0, "skipped_special": 0, "skipped_links": 0, "bytes": 0}

    def excluded(rel: str) -> bool:
        return any(fnmatch.fnmatch(rel, pat) or fnmatch.fnmatch(os.path.basename(rel), pat) for pat in f.excludes)

    ctx.stage(4, "Archiving the approved files")
    with tarfile.open(part, "w:gz") as tar:
        def add(path: Path, arc: str) -> None:
            st = os.lstat(path)
            if stat.S_ISLNK(st.st_mode):
                target = Path(os.path.normpath(path.parent / os.readlink(path)))
                if not (target == real_root or real_root in target.parents):
                    counts["skipped_links"] += 1
                    warnings.append(f"symbolic link {arc} points outside the approved path and was skipped")
                    return
                tar.add(path, arcname=arc, recursive=False)
            elif stat.S_ISDIR(st.st_mode):
                tar.add(path, arcname=arc, recursive=False)
                for child in sorted(os.listdir(path)):
                    rel = f"{arc}/{child}"
                    if not excluded(rel):
                        add(path / child, rel)
            elif stat.S_ISREG(st.st_mode):
                try:
                    with open(path, "rb"):
                        pass
                except OSError as e:
                    raise ExportError("unreadable_file", f"cannot read {arc}: {e.strerror}") from e
                tar.add(path, arcname=arc, recursive=False)
                counts["files"] += 1
                counts["bytes"] += st.st_size
            else:
                counts["skipped_special"] += 1

        try:
            add(root, root.name or "root")
        except ExportError:
            part.unlink(missing_ok=True)
            raise
    ctx.stage(5, "Verifying the archive")
    if counts["skipped_special"]:
        warnings.append(f"{counts['skipped_special']} device, socket or FIFO entries were skipped")
    final = ctx.staging / name
    part.rename(final)
    try:
        with tarfile.open(final) as t:
            n = len(t.getnames())
    except tarfile.TarError as e:
        raise ExportError("archive_invalid", f"the archive is unreadable: {e}") from e
    return Result([Artifact(name, final, "files_archive", sensitive=f.sensitive, meta={"source_path": f.path, **counts})], dict(CONSISTENCY),
                  {"path": f.path, "entries": n, **counts}, warnings, {"structure": [{"name": name, "check": "tar listing", "ok": True, "entries": n}], "restore_tested": False})  # fmt: skip

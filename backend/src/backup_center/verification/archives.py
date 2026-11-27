"""Structural verification of archives. Unsupported formats are reported as structurally unverified."""

from __future__ import annotations

import bz2
import gzip
import lzma
import tarfile
import zipfile
from pathlib import Path

from ..providers.postgresql.local import list_archive

CHUNK = 1024 * 1024


def _drain(fh) -> None:  # noqa: ANN001
    while fh.read(CHUNK):
        pass


def verify_archive(path: Path) -> tuple[str, str]:
    """Return (status, detail). status in passed|failed|not_tested."""
    name = path.name.lower()
    try:
        if name.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tbz2", ".tar.xz", ".tar", ".txz")):
            with tarfile.open(path, "r:*") as tf:
                n = 0
                for m in tf:  # iterating reads headers; extracting to null validates data streams + CRC
                    n += 1
                    if m.isfile():
                        f = tf.extractfile(m)
                        if f:
                            _drain(f)
            return "passed", f"tar readable, {n} members"
        if name.endswith(".gz"):
            with gzip.open(path, "rb") as g:
                _drain(g)
            return "passed", "gzip integrity ok"
        if name.endswith(".bz2"):
            with bz2.open(path, "rb") as b:
                _drain(b)
            return "passed", "bzip2 integrity ok"
        if name.endswith(".xz"):
            with lzma.open(path, "rb") as x:
                _drain(x)
            return "passed", "xz integrity ok"
        if name.endswith(".zip"):
            with zipfile.ZipFile(path) as z:
                bad = z.testzip()
            return ("failed", f"corrupt member {bad}") if bad else ("passed", "zip CRC ok")
        if name.endswith((".dump", ".backup", ".pgdump")):
            meta = list_archive(path)
            return "passed", f"pg_restore --list ok ({meta['toc_entries']} TOC entries)"
        if name.endswith(".sql"):
            with path.open("rb") as f:
                head = f.read(4096)
            if path.stat().st_size == 0:
                return "failed", "empty file"
            return "not_tested", "plain SQL: no structural validation available (header present)" if head else "empty"
    except Exception as e:  # noqa: BLE001
        return "failed", f"{type(e).__name__}: {e}"[:300]
    return "not_tested", "unsupported archive format"

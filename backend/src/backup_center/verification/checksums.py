"""Streaming SHA-256 and inventory comparison."""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

CHUNK = 1024 * 1024


def sha256_file(path: Path, *, should_cancel: Callable[[], bool] | None = None) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
            if should_cancel and should_cancel():
                raise InterruptedError("cancelled")
    return h.hexdigest()


@dataclass(frozen=True)
class FileEntry:
    path: str  # relative, posix
    size: int
    sha256: str | None = None


def walk_files(root: Path) -> Iterator[FileEntry]:
    """Regular files only (symlinks and special files are not followed or counted)."""
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d != ".rsync-partial")
        for n in sorted(filenames):
            p = Path(dirpath) / n
            if p.is_symlink() or not p.is_file():
                continue
            yield FileEntry(p.relative_to(root).as_posix(), p.stat().st_size)


def walk_empty_dirs(root: Path) -> list[str]:
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d != ".rsync-partial"]
        if not dirnames and not filenames and Path(dirpath) != root:
            out.append(Path(dirpath).relative_to(root).as_posix())
    return out


def parse_sha256sum_output(text: str) -> dict[str, str]:
    """Parse `sha256sum` output ("<hex>  <name>"). Names with newlines/backslashes are escaped by sha256sum
    (line starts with '\\'); those are unescaped here."""
    out: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        escaped = line.startswith("\\")
        if escaped:
            line = line[1:]
        digest, _, name = line.partition("  ")
        if len(digest) != 64:
            continue
        if escaped:
            name = name.replace("\\\\", "\x00").replace("\\n", "\n").replace("\x00", "\\")
        out[name] = digest
    return out


@dataclass
class InventoryDiff:
    missing: list[str]
    unexpected: list[str]
    size_mismatch: list[str]
    hash_mismatch: list[str]

    @property
    def ok(self) -> bool:
        return not (self.missing or self.unexpected or self.size_mismatch or self.hash_mismatch)

    def as_dict(self) -> dict:
        return {k: v[:200] for k, v in self.__dict__.items()} | {"counts": {k: len(v) for k, v in self.__dict__.items()}}


def compare_inventories(
    source: dict[str, tuple[int, str | None]], dest: dict[str, tuple[int, str | None]], *,
    check_count: bool = True, check_size: bool = True, check_hash: bool = True,
) -> InventoryDiff:  # fmt: skip
    missing = sorted(set(source) - set(dest)) if check_count else []
    unexpected = sorted(set(dest) - set(source)) if check_count else []
    size_bad, hash_bad = [], []
    for p in sorted(set(source) & set(dest)):
        s_size, s_hash = source[p]
        d_size, d_hash = dest[p]
        if check_size and s_size != d_size:
            size_bad.append(p)
        if check_hash and s_hash and d_hash and s_hash != d_hash:
            hash_bad.append(p)
        if check_hash and s_hash and not d_hash:
            hash_bad.append(p)
    return InventoryDiff(missing, unexpected, size_bad, hash_bad)

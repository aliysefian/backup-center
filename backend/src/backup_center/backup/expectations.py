"""Post-transfer expectation checks: catch backups that are technically valid but silently incomplete (empty or shrunken)."""

from __future__ import annotations

from dataclasses import dataclass

from ..core.config import ExpectationsConfig


@dataclass(frozen=True)
class Finding:
    resource: str
    code: str
    message: str
    suspect: bool = True  # False: informational note only, does not flag the snapshot

    def as_dict(self) -> dict:
        return {"resource": self.resource, "code": self.code, "message": self.message, "suspect": self.suspect}


def _present(paths: set[str], required: str) -> bool:
    return required in paths or any(p.startswith(required + "/") for p in paths)


def evaluate(resource: str, exp: ExpectationsConfig, inventory: dict[str, tuple[int, str]], previous: tuple[int, int] | None) -> list[Finding]:
    """`inventory`: relative path -> (size, mtime) of the source; `previous`: (file count, bytes) of the last snapshot, if any."""
    files = len(inventory)
    size = sum(v[0] for v in inventory.values())
    out: list[Finding] = []
    if files == 0 and not exp.allow_empty:
        if previous and previous[0] > 0:
            out.append(Finding(resource, "empty_transfer", f"{resource}: transferred 0 files but the previous snapshot had {previous[0]}"))
        else:
            out.append(Finding(resource, "empty_source", f"{resource}: the source directory is empty (set expectations.allow_empty if intended)", suspect=False))
    if exp.min_files is not None and files < exp.min_files:
        out.append(Finding(resource, "below_min_files", f"{resource}: {files} files, expected at least {exp.min_files}"))
    if exp.min_bytes is not None and size < exp.min_bytes:
        out.append(Finding(resource, "below_min_bytes", f"{resource}: {size} bytes, expected at least {exp.min_bytes}"))
    paths = set(inventory)
    for rp in exp.required_paths:
        if not _present(paths, rp):
            out.append(Finding(resource, "missing_required_path", f"{resource}: required path '{rp}' is missing"))
    if exp.max_shrink_percent is not None and previous:
        for label, prev, cur in (("files", previous[0], files), ("bytes", previous[1], size)):
            if prev > 0 and (prev - cur) * 100 > prev * exp.max_shrink_percent:
                out.append(Finding(resource, f"shrunk_{label}", f"{resource}: {label} dropped from {prev} to {cur} (more than {exp.max_shrink_percent}%)"))
    return out

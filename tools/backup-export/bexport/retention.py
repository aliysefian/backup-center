"""Local export retention. Independent of Backup Center: nothing here reads a central acknowledgement, and Backup Center cannot delete anything.

An export is deleted only if it is BOTH older than `minimum_age_hours` AND not among the newest `keep_last_successful` of its source. When the
protected exports alone exceed `max_export_bytes`, nothing protected is removed: the condition is reported (storage pressure) and generation is deferred.
"""

from __future__ import annotations

import os
import shutil
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .config import Config, Retention
from .util import EXPORT_ID_RE


@dataclass
class Export:
    provider: str
    source_id: str
    export_id: str
    path: Path
    size: int
    completed: datetime


def export_time(export_id: str) -> datetime:
    return datetime.strptime(export_id[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC)


def dir_size(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def list_exports(export_root: Path) -> list[Export]:
    out: list[Export] = []
    if not export_root.is_dir():
        return out
    for prov in sorted(export_root.iterdir()):
        if not prov.is_dir() or prov.name == "status" or prov.name.startswith("."):
            continue
        for src in sorted(prov.iterdir()):
            if not src.is_dir() or src.name.startswith("."):
                continue
            for ex in sorted(src.iterdir()):
                if ex.is_dir() and EXPORT_ID_RE.match(ex.name) and (ex / "manifest.json").is_file():
                    out.append(Export(prov.name, src.name, ex.name, ex, dir_size(ex), export_time(ex.name)))
    return out


def decide(exports: list[Export], rule: Retention, now: datetime) -> tuple[list[Export], list[Export]]:
    """(keep, delete) for the exports of ONE source."""
    ordered = sorted(exports, key=lambda e: e.export_id, reverse=True)
    protected_ids = {e.export_id for e in ordered[: rule.keep_last_successful]}
    cutoff = now - timedelta(hours=rule.minimum_age_hours)
    keep, delete = [], []
    for e in ordered:
        (keep if e.export_id in protected_ids or e.completed > cutoff else delete).append(e)
    return keep, delete


def apply(cfg: Config, *, now: datetime | None = None, dry_run: bool = False) -> dict:
    now = now or datetime.now(UTC)
    by_src: dict[str, list[Export]] = {}
    for e in list_exports(cfg.export_dir):
        by_src.setdefault(e.source_id, []).append(e)
    deleted, kept = [], []
    for sid, ex in by_src.items():
        keep, delete = decide(ex, cfg.source_retention.get(sid, cfg.retention), now)
        kept += keep
        for e in delete:
            if not dry_run:
                hidden = e.path.with_name(".deleting-" + e.export_id)  # leaves the listing atomically before the slow delete
                os.rename(e.path, hidden)
                shutil.rmtree(hidden, ignore_errors=True)
            deleted.append(e)
    total = sum(e.size for e in kept)
    limit = cfg.retention.max_export_bytes
    pressure = limit is not None and total > limit
    # leftovers of interrupted publications or deletions
    cleaned = 0
    if not dry_run and cfg.export_dir.is_dir():
        for p in cfg.export_dir.glob("*/*/.deleting-*"):
            shutil.rmtree(p, ignore_errors=True)
            cleaned += 1
    return {"deleted": [f"{e.source_id}/{e.export_id}" for e in deleted], "kept": len(kept), "protected_bytes": total, "storage_pressure": pressure, "limit_bytes": limit, "cleaned_partials": cleaned}


def clean_staging(cfg: Config, *, older_than_minutes: int, locked: set[str]) -> int:
    n = 0
    if not cfg.staging_dir.is_dir():
        return 0
    cutoff = datetime.now(UTC).timestamp() - older_than_minutes * 60
    for d in cfg.staging_dir.iterdir():
        if d.is_dir() and d.name not in locked and d.stat().st_mtime < cutoff:
            shutil.rmtree(d, ignore_errors=True)
            n += 1
    return n

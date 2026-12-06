"""Setup readiness: is a source really covered and is its data safe from a single failure? Advisory, never blocks a backup."""

from __future__ import annotations

import os
import shutil
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import Settings, SourceConfig
from ..models import Job, Setting, Source, StorageRepository
from ..models.base import utcnow
from ..storage.layout import MARKER

# Setup items that stop a source from being shown as "protected" when BC_REQUIRE_SETUP_FOR_PROTECTED is on. Having no offsite
# repository at all is a legitimate single-host choice and never blocks; an assigned but untested one does.
BLOCKING_CODES = {"coverage_unconfirmed", "preview_errors", "offsite_untested"}


def _coverage_key(source_id: str) -> str:
    return f"coverage:{source_id}"


def latest_preview(s: Session, src: Source) -> dict[str, Any] | None:
    job = s.scalars(select(Job).where(Job.source_id == src.id, Job.kind == "source_preview").order_by(Job.created_at.desc())).first()
    if job is None:
        return None
    res = job.result or {}
    return {"job_id": job.id, "state": job.state, "finished_at": job.finished_at, "stale": job.config_revision != src.revision,
            "ok": bool(res.get("ok")) if job.state in ("COMPLETED", "COMPLETED_WITH_WARNINGS") else None, "result": res or None}


def coverage_confirmed(s: Session, src: Source) -> dict[str, Any] | None:
    row = s.get(Setting, _coverage_key(src.id))
    return dict(row.value) if row and row.value.get("revision") == src.revision else None


def confirm_coverage(s: Session, src: Source, actor: str) -> dict[str, Any]:
    prev = latest_preview(s, src)
    if not prev or prev["stale"] or prev["ok"] is not True:
        raise ValueError("run a preview of the current configuration first; it must finish without errors")
    value = {"revision": src.revision, "by": actor, "at": utcnow().isoformat(), "job_id": prev["job_id"]}
    row = s.get(Setting, _coverage_key(src.id))
    if row:
        row.value = value
    else:
        s.add(Setting(key=_coverage_key(src.id), value=value))
    return value


def source_setup(s: Session, src: Source) -> dict[str, Any]:
    cfg = SourceConfig.from_stored(src.config)
    prev = latest_preview(s, src)
    confirmed = coverage_confirmed(s, src)
    issues: list[dict[str, str]] = []
    if prev and not prev["stale"] and prev["ok"] is False:
        issues.append({"severity": "error", "code": "preview_errors", "message": "The coverage preview found problems; fix them before relying on this source."})
    if not confirmed:
        issues.append({"severity": "warning", "code": "coverage_unconfirmed", "message": "What this source captures has not been reviewed: run the preview and confirm coverage."})
    repos = [r for r in s.scalars(select(StorageRepository).where(StorageRepository.enabled.is_(True))) if (r.assignments or {}).get(src.id)]
    if not repos:
        issues.append({"severity": "warning", "code": "no_offsite", "message": "No offsite repository is assigned: every copy of this source lives on this one host."})
    for r in repos:
        if r.last_checked_at is None:
            issues.append({"severity": "warning", "code": "offsite_untested", "message": f"Offsite repository {r.name} has never passed a connection test."})
        elif utcnow() - r.last_checked_at > timedelta(days=30):
            issues.append({"severity": "warning", "code": "offsite_test_old", "message": f"Offsite repository {r.name} was last tested more than 30 days ago."})
    return {"source_id": src.id, "revision": src.revision, "enabled": cfg.enabled, "preview": prev, "coverage_confirmed": confirmed, "issues": issues,
            "complete": not issues}


def storage_health(st: Settings, has_offsite: bool) -> dict[str, Any]:
    """Every storage location with mount identity and capacity, plus failure-domain warnings."""
    locations = []
    for name, path in (("metadata (data)", st.data_dir), ("verified", st.verified_dir), ("repositories", st.repositories_dir), ("staging", st.staging_dir),
                       ("quarantine", st.quarantine_dir), ("recovery", st.recovery_dir), ("exports", st.exports_dir), ("logs", st.logs_dir)):
        p = Path(path)
        item: dict[str, Any] = {"name": name, "path": str(p), "exists": p.is_dir(), "marker": (p / MARKER).exists(), "device": None, "mount_point": None, "free": None, "total": None}
        if p.is_dir():
            item["device"] = os.stat(p).st_dev
            probe = p.resolve()
            while not os.path.ismount(probe) and probe != probe.parent:
                probe = probe.parent
            item["mount_point"] = str(probe)
            u = shutil.disk_usage(p)
            item["free"], item["total"] = u.free, u.total
        locations.append(item)
    warnings: list[dict[str, str]] = []
    for loc in locations:
        if not loc["exists"]:
            warnings.append({"severity": "error", "code": "missing", "message": f"{loc['name']}: {loc['path']} does not exist"})
        elif st.require_storage_markers and loc["name"] != "logs" and not loc["marker"]:
            warnings.append({"severity": "error", "code": "no_marker", "message": f"{loc['name']}: marker {MARKER} missing in {loc['path']} (the mount may be absent or uninitialised)"})
        if loc["total"] and loc["free"] is not None and loc["free"] < max(st.min_free_bytes, loc["total"] * st.min_free_percent / 100):
            warnings.append({"severity": "error", "code": "low_space", "message": f"{loc['name']}: free space below the reserve"})
    by = {loc["name"]: loc for loc in locations}
    if by["metadata (data)"]["device"] is not None and by["metadata (data)"]["device"] == by["verified"]["device"]:
        warnings.append({"severity": "warning", "code": "shared_disk", "message": "The metadata database and the backups share one filesystem: a single disk failure loses both."})
    mdir = st.metadata_backup_dir
    if mdir is None:
        warnings.append({"severity": "warning", "code": "metadata_unprotected", "message": "The metadata database (users, sources, schedules, audit log) has no automated backup. Set BC_METADATA_BACKUP_DIR."})
    elif mdir.is_dir() and by["metadata (data)"]["device"] == os.stat(mdir).st_dev:
        warnings.append({"severity": "warning", "code": "metadata_same_disk", "message": "Metadata backups are on the same filesystem as the database."})
    if not has_offsite:
        warnings.append({"severity": "warning", "code": "single_host", "message": "No enabled offsite repository: all backup data is on this one host."})
    warnings.append({"severity": "info", "code": "escrow", "message": "Keys cannot be checked automatically: confirm that restic_password, manifest_signing_key and offsite_key exist in off-host escrow."})
    return {"locations": locations, "warnings": warnings, "ok": not any(w["severity"] == "error" for w in warnings)}


def in_maintenance_window(st: Settings, now: Any) -> bool:
    """True when heavy jobs (prune, full repository check) may start. No window configured means always."""
    from datetime import time as dtime
    from zoneinfo import ZoneInfo

    w = st.maintenance_window
    if not w:
        return True
    try:
        a, b = w.split("-")
        start, end = dtime.fromisoformat(a.strip()), dtime.fromisoformat(b.strip())
    except ValueError:
        return True  # a malformed window must never stop maintenance
    local = now.astimezone(ZoneInfo(st.timezone)).time()
    return start <= local < end if start <= end else (local >= start or local < end)

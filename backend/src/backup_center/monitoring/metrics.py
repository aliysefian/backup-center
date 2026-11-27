"""Prometheus text exposition built from the metadata DB."""

from __future__ import annotations

import shutil
from datetime import timedelta

from sqlalchemy import func, select

from ..core.config import get_settings
from ..core.db import session_scope
from ..models import Heartbeat, Job, Snapshot, Source
from ..models.base import utcnow


def render() -> str:
    st = get_settings()
    now = utcnow()
    out: list[str] = []

    def metric(name: str, help_: str, typ: str, rows: list[tuple[dict, float]]) -> None:
        out.append(f"# HELP {name} {help_}")
        out.append(f"# TYPE {name} {typ}")
        for labels, v in rows:
            lab = ",".join(f'{k}="{val}"' for k, val in labels.items())
            out.append(f"{name}{{{lab}}} {v}" if lab else f"{name} {v}")

    with session_scope() as s:
        sources = s.scalars(select(Source)).all()
        last_ok = {sid: ts for sid, ts in s.execute(select(Snapshot.source_id, func.max(Snapshot.created_at)).group_by(Snapshot.source_id)).all()}
        metric("backup_center_last_verified_backup_timestamp_seconds", "Unix time of the last verified snapshot", "gauge",
               [({"source": x.id}, last_ok[x.id].timestamp()) for x in sources if x.id in last_ok])  # fmt: skip
        metric("backup_center_last_verified_backup_age_seconds", "Age of the last verified snapshot", "gauge",
               [({"source": x.id}, (now - last_ok[x.id]).total_seconds()) for x in sources if x.id in last_ok])  # fmt: skip
        by_state = s.execute(select(Job.state, func.count()).group_by(Job.state)).all()
        metric("backup_center_jobs", "Jobs by state", "gauge", [({"state": a}, float(b)) for a, b in by_state])
        hb = s.scalars(select(Heartbeat)).all()
        metric("backup_center_heartbeat_age_seconds", "Seconds since component heartbeat", "gauge",
               [({"component": h.component.split(":")[0]}, (now - h.at).total_seconds()) for h in hb])  # fmt: skip
        cutoff = now - timedelta(days=1)
        fails = s.scalar(select(func.count()).select_from(Job).where(Job.state.in_(("FAILED", "QUARANTINED")), Job.finished_at > cutoff)) or 0
        metric("backup_center_failed_jobs_24h", "Failed or quarantined jobs in the last 24h", "gauge", [({}, float(fails))])
    try:
        u = shutil.disk_usage(st.verified_dir)
        metric("backup_center_storage_free_bytes", "Free bytes on backup storage", "gauge", [({}, float(u.free))])
        metric("backup_center_storage_total_bytes", "Total bytes on backup storage", "gauge", [({}, float(u.total))])
    except OSError:
        pass
    return "\n".join(out) + "\n"

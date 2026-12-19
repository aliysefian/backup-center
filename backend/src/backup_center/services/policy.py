"""Resource-aware scheduling: per-server limits applied when a job is claimed (concurrency, backup windows, priority) and, for application
backups, when it starts (disk space, load). Nothing here changes anything on the production server: it only decides WHEN Backup Center runs.

No policy configured = exactly the previous behaviour. Deferral never consumes retries and never starves a backup: after
`max_deferral_minutes` the backup runs anyway (with a warning)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..core.config import ServerPolicy, get_settings
from ..models import RUNNING_STATES, Job, Source
from ..models.base import utcnow
from . import infrastructure as infra

DB_BACKUP_TYPES = ("postgresql", "postgresql_logical")


class Deferred(Exception):
    """Raised by a runner before it does any work: put the job back in the queue for `delay_seconds` without counting a retry."""

    def __init__(self, reason: str, delay_seconds: int = 300):
        super().__init__(reason)
        self.reason, self.delay_seconds = reason, delay_seconds


def policy_for(s: Session, server_key: str | None) -> ServerPolicy | None:
    srv = infra.find_server(s, server_key)
    if srv is None or not srv.policy:
        return None
    return ServerPolicy.model_validate(srv.policy)


def in_window(p: ServerPolicy, now: datetime) -> bool:
    if not p.window_start or not p.window_end:
        return True
    tz = ZoneInfo(p.window_timezone or get_settings().timezone)
    cur = now.astimezone(tz).strftime("%H:%M")
    a, b = p.window_start, p.window_end
    return a <= cur < b if a <= b else (cur >= a or cur < b)


def is_database_job(s: Session, job: Job) -> bool:
    src = s.get(Source, job.source_id)
    if src is None or job.kind != "backup":
        return False
    cfg = (src.config or {})
    return bool(cfg.get("postgresql")) or (cfg.get("application") or {}).get("type") in DB_BACKUP_TYPES


def can_start(s: Session, job: Job, now: datetime) -> tuple[bool, str | None]:
    """Server-level admission control for a QUEUED job. (True, None) when the job may be claimed."""
    p = policy_for(s, job.server_key)
    if p is None or job.kind in ("connection_test", "app_discovery", "infra_discovery"):
        return True, None
    if job.trigger == "scheduled" and not in_window(p, now):
        return False, f"outside the backup window {p.window_start}-{p.window_end}"
    running = s.scalars(select(Job).where(Job.server_key == job.server_key, Job.state.in_(RUNNING_STATES), Job.lease_expires_at > now, Job.id != job.id)).all()
    backups = [j for j in running if j.kind == "backup"]
    if p.max_concurrent_backups is not None and len(backups) >= p.max_concurrent_backups:
        return False, f"{len(backups)} backup(s) already running on this server (limit {p.max_concurrent_backups})"
    if p.max_concurrent_database_backups is not None and is_database_job(s, job):
        dbs = [j for j in backups if is_database_job(s, j)]
        if len(dbs) >= p.max_concurrent_database_backups:
            return False, f"{len(dbs)} database backup(s) already running on this server (limit {p.max_concurrent_database_backups})"
    return True, None


def priority_of(s: Session, job: Job) -> int:
    p = policy_for(s, job.server_key)
    return p.priority if p else 0


def transfers_in_progress(s: Session, server_key: str | None, exclude: str) -> int:
    return int(s.scalar(select(func.count()).select_from(Job).where(Job.server_key == server_key, Job.state == "FILE_TRANSFER", Job.lease_expires_at > utcnow(), Job.id != exclude)) or 0)


def remote_conditions(p: ServerPolicy, probe: dict[str, Any]) -> str | None:
    """A reason to defer from facts read on the host (`load1`, `cpus`, `free_percent`), or None."""
    if p.defer_on_high_load and p.load_threshold and probe.get("cpus"):
        per_cpu = probe["load1"] / probe["cpus"]
        if per_cpu > p.load_threshold:
            return f"load average {probe['load1']:.2f} on {probe['cpus']} CPU(s) is above the threshold {p.load_threshold}"
    if p.min_free_disk_percent is not None and probe.get("free_percent") is not None and probe["free_percent"] < p.min_free_disk_percent:
        return f"only {probe['free_percent']:.1f}% free on the staging filesystem (minimum {p.min_free_disk_percent}%)"
    return None


def deferral_exhausted(job: Job, p: ServerPolicy, now: datetime) -> bool:
    first = (job.params or {}).get("first_deferred_at")
    return bool(first) and (now - datetime.fromisoformat(str(first))).total_seconds() > p.max_deferral_minutes * 60


def server_policy_of_source(s: Session, cfg_raw: dict[str, Any]) -> ServerPolicy | None:
    from .jobs import server_key_of

    return policy_for(s, server_key_of(cfg_raw))


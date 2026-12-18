"""Durable job queue on top of the metadata DB: enqueue, claim (transactional), lease, recover, cancel."""

from __future__ import annotations

import random
from datetime import timedelta
from typing import Any

from sqlalchemy import and_, func, select, update
from sqlalchemy.orm import Session

from ..core.config import get_settings
from ..core.db import session_scope
from ..models import ACTIVE_STATES, NON_EXCLUSIVE_KINDS, RUNNING_STATES, TERMINAL_STATES, Job, JobEvent, JobTransition, Source
from ..models.base import new_id, utcnow


class ActiveJobExists(Exception):
    def __init__(self, job: Job):
        super().__init__(f"source {job.source_id} already has an active job ({job.id}, {job.state})")
        self.job_id = job.id
        self.state = job.state


def server_key_of(config: dict[str, Any]) -> str | None:
    """`host:port` of the SSH endpoint a source talks to: the unit of per-server concurrency limits."""
    ssh = (config or {}).get("ssh") or {}
    return f"{str(ssh['host']).lower()}:{ssh.get('port', 22)}" if ssh.get("host") else None


def enqueue(
    s: Session, source_id: str, *, kind: str = "backup", trigger: str = "manual", params: dict[str, Any] | None = None,
    requested_by: str | None = None, schedule_key: str | None = None, delay_seconds: float = 0,
) -> Job:  # fmt: skip
    """Create a QUEUED job. Raises ActiveJobExists if the source already has a non-terminal job."""
    src = s.get(Source, source_id)
    if src is None:
        raise LookupError(f"unknown source {source_id}")
    if schedule_key and s.scalar(select(Job.id).where(Job.schedule_key == schedule_key)):
        raise ActiveJobExists(s.scalars(select(Job).where(Job.schedule_key == schedule_key)).one())
    if kind not in NON_EXCLUSIVE_KINDS:
        # BEGIN IMMEDIATE serialises writers, so this check cannot race; the partial unique index is the backstop
        existing = s.scalars(select(Job).where(and_(Job.source_id == source_id, Job.state.in_(ACTIVE_STATES), Job.kind.not_in(NON_EXCLUSIVE_KINDS)))).first()
        if existing:
            raise ActiveJobExists(existing)
    job = Job(
        id=new_id(), kind=kind, source_id=source_id, trigger=trigger, params=params or {}, requested_by=requested_by,
        schedule_key=schedule_key, config_revision=src.revision, available_at=utcnow() + timedelta(seconds=delay_seconds), server_key=server_key_of(src.config),
    )  # fmt: skip
    s.add(job)
    s.flush()
    s.add(JobTransition(job_id=job.id, from_state=None, to_state="QUEUED", note=f"{kind} via {trigger}"))
    s.add(JobEvent(job_id=job.id, kind="state", message="QUEUED", data={"state": "QUEUED"}))
    return job


def transition(s: Session, job: Job, to: str, note: str | None = None) -> None:
    frm = job.state
    job.state = to
    now = utcnow()
    if to in TERMINAL_STATES:
        job.finished_at = now
        job.lease_owner = None
        job.lease_expires_at = None
    s.add(JobTransition(job_id=job.id, from_state=frm, to_state=to, at=now, note=note))
    s.add(JobEvent(job_id=job.id, ts=now, kind="state", message=to, data={"state": to, "from": frm, "note": note}))


def claim_next(owner: str, kinds: tuple[str, ...] | None = None) -> str | None:
    """Atomically claim one runnable job (BEGIN IMMEDIATE serialises claimers). Returns the job id."""
    st = get_settings()
    now = utcnow()
    with session_scope() as s:
        running = s.scalar(
            select(func.count()).select_from(Job).where(Job.state.in_(RUNNING_STATES), Job.lease_expires_at > now)
        ) or 0  # fmt: skip
        if running >= st.max_parallel_jobs:
            return None
        q = select(Job).where(Job.state.in_(("QUEUED", "RETRYING")), Job.available_at <= now).order_by(Job.available_at, Job.created_at).limit(50)
        if kinds:
            q = q.where(Job.kind.in_(kinds))
        from . import policy  # server-level admission control (no policy configured = unchanged behaviour)

        candidates = list(s.scalars(q))
        if not candidates:
            return None
        candidates.sort(key=lambda j: (-policy.priority_of(s, j), j.available_at, j.created_at))
        job = None
        for cand in candidates:
            ok, why = policy.can_start(s, cand, now)
            if ok:
                job = cand
                break
            if cand.deferral_reason != why:
                cand.deferral_reason = why  # visible in the UI: why this job is still waiting
        if job is None:
            return None
        job.deferral_reason = None
        job.deferred_until = None
        job.lease_owner = owner
        job.lease_expires_at = now + timedelta(seconds=st.lease_seconds)
        job.heartbeat_at = now
        job.attempt += 1
        if job.started_at is None:
            job.started_at = now
        transition(s, job, "PREFLIGHT", f"claimed by {owner} (attempt {job.attempt})")
        return job.id


def heartbeat(job_id: str, owner: str) -> bool:
    """Extend the lease. Returns False when the lease was lost (job recovered/cancelled elsewhere)."""
    st = get_settings()
    now = utcnow()
    with session_scope() as s:
        res = s.execute(
            update(Job).where(Job.id == job_id, Job.lease_owner == owner)
            .values(lease_expires_at=now + timedelta(seconds=st.lease_seconds), heartbeat_at=now)
        )  # fmt: skip
        return (res.rowcount or 0) > 0  # type: ignore[attr-defined]


def backoff_seconds(retry: int) -> float:
    base = get_settings().retry_base_seconds
    return float(min(base * (2 ** max(retry - 1, 0)), 3600) * random.uniform(0.8, 1.2))


def recover_stale() -> list[str]:
    """Jobs whose worker vanished (expired lease) are marked INTERRUPTED and re-queued (idempotent resume)."""
    st = get_settings()
    now = utcnow()
    recovered: list[str] = []
    with session_scope() as s:
        stale = s.scalars(select(Job).where(Job.state.in_(RUNNING_STATES), Job.lease_expires_at < now)).all()
        for job in stale:
            transition(s, job, "INTERRUPTED", f"lease expired (worker {job.lease_owner} lost)")
            job.lease_owner = None
            job.lease_expires_at = None
            if job.cancel_requested:
                transition(s, job, "CANCELLED", "cancelled while worker was down")
            elif job.attempt <= st.retry_attempts:
                job.retry_count += 1
                job.available_at = now + timedelta(seconds=min(backoff_seconds(job.retry_count), 120))
                transition(s, job, "QUEUED", "resuming after interruption")
            else:
                job.error = {"code": "interrupted", "message": "worker lost repeatedly; retry limit reached", "transient": False}
                transition(s, job, "FAILED", "too many interruptions")
            recovered.append(job.id)
    return recovered


def request_cancel(s: Session, job_id: str) -> Job:
    job = s.get(Job, job_id)
    if job is None:
        raise LookupError(job_id)
    if job.state in TERMINAL_STATES:
        return job
    job.cancel_requested = True
    s.add(JobEvent(job_id=job.id, level="WARNING", message="cancellation requested", kind="log"))
    if job.state in ("QUEUED", "RETRYING"):
        transition(s, job, "CANCELLED", "cancelled before start")
    return job


def retry_job(s: Session, job_id: str, requested_by: str | None) -> Job:
    """Create a new job from a failed one (same kind/params)."""
    old = s.get(Job, job_id)
    if old is None:
        raise LookupError(job_id)
    if old.state not in ("FAILED", "CANCELLED", "QUARANTINED", "INTERRUPTED"):
        raise ValueError(f"job in state {old.state} cannot be retried")
    return enqueue(s, old.source_id, kind=old.kind, trigger="retry", params=old.params, requested_by=requested_by)


def log_event(job_id: str, level: str, message: str, kind: str = "log", data: dict | None = None) -> None:
    from ..core.logging import redact

    with session_scope() as s:
        s.add(JobEvent(job_id=job_id, level=level, kind=kind, message=redact(message)[:8000], data=data))

"""Execution context passed through the pipeline: DB-backed logging, state, progress and cancellation."""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from sqlalchemy import select

from ..core.config import Settings, SourceConfig
from ..core.db import session_scope
from ..models import Job, JobResource, utcnow
from ..services import jobs as jobsvc


class JobCancelled(Exception):
    pass


class JobContext:
    def __init__(self, job_id: str, owner: str, settings: Settings, cfg: SourceConfig, revision: int):
        self.job_id = job_id
        self.owner = owner
        self.settings = settings
        self.cfg = cfg
        self.revision = revision
        self._last_cancel_check = 0.0
        self._cancelled = False
        self._stage_started: tuple[str, float] | None = None
        self._last_progress = 0.0
        self.warnings: list[str] = []
        self.lost_lease = False
        self._trigger: str | None = None

    @property
    def trigger(self) -> str:
        """manual | scheduled | group | retry | api | cli (read once from the job row)."""
        if self._trigger is None:
            with session_scope() as s:
                self._trigger = s.scalar(select(Job.trigger).where(Job.id == self.job_id)) or "manual"
        return self._trigger

    # logging ---------------------------------------------------------------------------------------
    def log(self, level: str, msg: str, data: dict | None = None) -> None:
        jobsvc.log_event(self.job_id, level, msg, "log", data)

    def warn(self, msg: str) -> None:
        self.warnings.append(msg)
        self.log("WARNING", msg)

    # state -----------------------------------------------------------------------------------------
    def set_state(self, state: str, note: str | None = None) -> None:
        now = time.monotonic()
        with session_scope() as s:
            job = s.get(Job, self.job_id)
            assert job
            if self._stage_started:
                name, t0 = self._stage_started
                d = dict(job.stage_durations or {})
                d[name] = round(d.get(name, 0.0) + now - t0, 2)
                job.stage_durations = d
            if job.state != state:
                jobsvc.transition(s, job, state, note)
        self._stage_started = (state, now)
        self.check_cancel()

    def close_stage(self) -> None:
        if self._stage_started:
            name, t0 = self._stage_started
            with session_scope() as s:
                job = s.get(Job, self.job_id)
                if job:
                    d = dict(job.stage_durations or {})
                    d[name] = round(d.get(name, 0.0) + time.monotonic() - t0, 2)
                    job.stage_durations = d
            self._stage_started = None

    # cancellation ----------------------------------------------------------------------------------
    def should_cancel(self) -> bool:
        if self._cancelled:
            return True
        now = time.monotonic()
        if now - self._last_cancel_check < 1.0:
            return False
        self._last_cancel_check = now
        with session_scope() as s:
            flag = s.scalar(select(Job.cancel_requested).where(Job.id == self.job_id))
        self._cancelled = bool(flag) or self.lost_lease
        return self._cancelled

    def check_cancel(self) -> None:
        self._last_cancel_check = 0.0
        if self.should_cancel():
            raise JobCancelled()

    # resources & progress --------------------------------------------------------------------------
    def declare_resource(self, kind: str, name: str, required: bool = True, **fields: Any) -> None:
        with session_scope() as s:
            r = s.scalars(select(JobResource).where(JobResource.job_id == self.job_id, JobResource.kind == kind, JobResource.name == name)).first()
            if r is None:
                r = JobResource(job_id=self.job_id, kind=kind, name=name, required=required)
                s.add(r)
            for k, v in fields.items():
                setattr(r, k, v)

    def update_resource(self, kind: str, name: str, **fields: Any) -> None:
        with session_scope() as s:
            r = s.scalars(select(JobResource).where(JobResource.job_id == self.job_id, JobResource.kind == kind, JobResource.name == name)).one()
            for k, v in fields.items():
                if k == "details":
                    r.details = {**(r.details or {}), **v}
                else:
                    setattr(r, k, v)
            if {"bytes_done", "bytes_total", "status"} & fields.keys():
                self._aggregate(s)

    def _aggregate(self, s) -> None:  # noqa: ANN001
        res = s.scalars(select(JobResource).where(JobResource.job_id == self.job_id)).all()
        job = s.get(Job, self.job_id)
        assert job
        job.bytes_done = sum(r.bytes_done or 0 for r in res)
        totals = [r.bytes_total for r in res if r.status != "skipped"]
        # only report a total when *every* active resource has a measured total
        job.bytes_total = sum(totals) if totals and all(t is not None for t in totals) else None

    def progress(self, kind: str, name: str, done: int, total: int | None, speed: float | None = None, force: bool = False) -> None:
        now = time.monotonic()
        if not force and now - self._last_progress < 1.0:
            return
        self._last_progress = now
        self.update_resource(kind, name, bytes_done=done, bytes_total=total, status="running")
        with session_scope() as s:
            job = s.get(Job, self.job_id)
            assert job
            job.speed_bps = speed
        jobsvc.log_event(self.job_id, "INFO", f"{name}: {done} bytes", "progress", {"resource": name, "done": done, "total": total, "speed_bps": speed})

    def put(self, **fields: Any) -> None:
        with session_scope() as s:
            job = s.get(Job, self.job_id)
            assert job
            for k, v in fields.items():
                setattr(job, k, v)

    def started_at(self) -> datetime:
        with session_scope() as s:
            job = s.get(Job, self.job_id)
            assert job and job.started_at
            return job.started_at

    def now(self) -> datetime:
        return utcnow()

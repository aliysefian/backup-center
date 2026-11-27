from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from ...core.db import get_session, session_scope
from ...models import TERMINAL_STATES, Job, JobEvent, JobTransition
from ...models.base import utcnow
from ...schemas.api import JobDetail, JobOut, Page, ResourceOut
from ...security import auth
from ...services import jobs as jobsvc
from ..deps import paginate

router = APIRouter(tags=["jobs"])
DB = Annotated[Session, Depends(get_session)]


def _detail(s: Session, job: Job) -> JobDetail:
    now = utcnow()
    elapsed = ((job.finished_at or now) - job.started_at).total_seconds() if job.started_at else None
    eta = None
    if job.finished_at is None and job.bytes_total and job.bytes_done and job.speed_bps and job.speed_bps > 0:
        eta = max(job.bytes_total - job.bytes_done, 0) / job.speed_bps  # only when measurable
    trans = s.scalars(select(JobTransition).where(JobTransition.job_id == job.id).order_by(JobTransition.id)).all()
    base = JobOut.model_validate(job).model_dump()
    return JobDetail(
        **base, config_revision=job.config_revision, stage_durations=job.stage_durations or {}, result=job.result,
        report_path=job.report_path, available_at=job.available_at, resources=[ResourceOut.model_validate(r) for r in job.resources],
        transitions=[{"from": t.from_state, "to": t.to_state, "at": t.at.isoformat(), "note": t.note} for t in trans],
        elapsed_seconds=elapsed, eta_seconds=eta,
    )  # fmt: skip


@router.get("/jobs", response_model=Page[JobOut])
def list_jobs(
    s: DB, p: auth.Viewer, source_id: str | None = None, state: str | None = None, trigger: str | None = None, kind: str | None = None,
    since: datetime | None = None, until: datetime | None = None, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
) -> Page[JobOut]:  # fmt: skip
    q = select(Job).order_by(Job.created_at.desc())
    conds = []
    if source_id:
        conds.append(Job.source_id == source_id)
    if state:
        conds.append(Job.state.in_(state.split(",")))
    if trigger:
        conds.append(Job.trigger == trigger)
    if kind:
        conds.append(Job.kind.in_(kind.split(",")))
    else:
        conds.append(Job.kind != "connection_test")
    if since:
        conds.append(Job.created_at >= since)
    if until:
        conds.append(Job.created_at <= until)
    rows, total = paginate(s, q.where(and_(*conds)), page, page_size)
    return Page(items=[JobOut.model_validate(r) for r in rows], total=total, page=page, page_size=page_size)


@router.get("/jobs/{job_id}", response_model=JobDetail)
def get_job(job_id: str, s: DB, p: auth.Viewer) -> JobDetail:
    job = s.get(Job, job_id)
    if not job:
        raise HTTPException(404, "job not found")
    return _detail(s, job)


@router.post("/jobs/{job_id}/cancel", response_model=JobOut)
def cancel_job(job_id: str, request: Request, s: DB, p: auth.Operator) -> Job:
    try:
        job = jobsvc.request_cancel(s, job_id)
    except LookupError as e:
        raise HTTPException(404, "job not found") from e
    auth.audit(s, p.name, "job.cancel", job_id, ip=auth.client_ip(request))
    return job


@router.post("/jobs/{job_id}/retry", response_model=JobOut, status_code=202)
def retry_job(job_id: str, request: Request, s: DB, p: auth.Operator) -> Job:
    try:
        job = jobsvc.retry_job(s, job_id, p.name)
    except LookupError as e:
        raise HTTPException(404, "job not found") from e
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"a job is already active for this source ({e.job_id})") from e
    auth.audit(s, p.name, "job.retry", job_id, {"new_job": job.id}, auth.client_ip(request))
    return job


@router.get("/jobs/{job_id}/logs")
def job_logs(
    job_id: str, s: DB, p: auth.Viewer, level: str | None = None, q: str | None = None, after_id: int = 0, limit: int = Query(500, ge=1, le=5000),
) -> dict:  # fmt: skip
    stmt = select(JobEvent).where(JobEvent.job_id == job_id, JobEvent.kind == "log", JobEvent.id > after_id)
    if level:
        stmt = stmt.where(JobEvent.level.in_(level.upper().split(",")))
    if q:
        stmt = stmt.where(JobEvent.message.ilike(f"%{q}%"))
    rows = s.scalars(stmt.order_by(JobEvent.id).limit(limit)).all()
    return {"items": [{"id": r.id, "ts": r.ts.isoformat(), "level": r.level, "message": r.message} for r in rows], "has_more": len(rows) == limit}


def _fmt(e: JobEvent) -> str:
    payload = {"id": e.id, "ts": e.ts.isoformat(), "level": e.level, "message": e.message, "data": e.data}
    return f"id: {e.id}\nevent: {e.kind}\ndata: {json.dumps(payload)}\n\n"


@router.get("/jobs/{job_id}/events")
def job_events(job_id: str, request: Request, p: auth.Viewer, last_event_id: int | None = Query(None)) -> StreamingResponse:
    """Server-Sent Events. Reconnect with the Last-Event-ID header (automatic in EventSource) to replay missed events."""
    hdr = request.headers.get("last-event-id")
    cursor = last_event_id if last_event_id is not None else (int(hdr) if hdr and hdr.isdigit() else 0)
    with session_scope() as s:
        if not s.get(Job, job_id):
            raise HTTPException(404, "job not found")

    def gen():  # noqa: ANN202
        nonlocal cursor
        yield "retry: 2000\n\n"
        idle = 0.0
        while True:
            with session_scope() as s:
                rows = s.scalars(select(JobEvent).where(JobEvent.job_id == job_id, JobEvent.id > cursor).order_by(JobEvent.id).limit(500)).all()
                job = s.get(Job, job_id)
                done = job is None or job.state in TERMINAL_STATES
                snap = {"state": job.state, "bytes_done": job.bytes_done, "bytes_total": job.bytes_total, "speed_bps": job.speed_bps} if job else {}
            for r in rows:
                cursor = r.id
                yield _fmt(r)
            if rows:
                yield f"id: {cursor}\nevent: job\ndata: {json.dumps(snap)}\n\n"
                idle = 0.0
            elif done:
                yield f"id: {cursor}\nevent: end\ndata: {json.dumps(snap)}\n\n"
                return
            else:
                idle += 0.7
                if idle >= 15:
                    yield ": keepalive\n\n"
                    idle = 0.0
            time.sleep(0.7)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

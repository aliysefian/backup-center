"""Application-aware backups: dashboard, execution timeline, discovery, recovery readiness and restore verification."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from ...core.config import SourceConfig, get_settings
from ...core.db import get_session
from ...models import Job, Snapshot, Source
from ...schemas.api import JobOut
from ...security import auth
from ...services import application as appsvc
from ...services import jobs as jobsvc

router = APIRouter(tags=["applications"])
DB = Annotated[Session, Depends(get_session)]


@router.get("/applications")
def applications(s: DB, p: auth.Viewer) -> dict[str, Any]:
    """Protected applications with their last native backup, last verified backup, RPO, readiness, dependencies and trends."""
    return {"items": appsvc.overview(s, get_settings())}


@router.get("/jobs/{job_id}/execution")
def execution(job_id: str, s: DB, p: auth.Viewer) -> dict[str, Any]:
    """Stage timeline of an application-aware backup (404 for classic jobs)."""
    d = appsvc.execution_detail(s, job_id)
    if d is None:
        raise HTTPException(404, "this job has no application execution")
    return d


@router.post("/sources/{source_id}/applications/discover", response_model=JobOut, status_code=202)
def discover(source_id: str, request: Request, s: DB, p: auth.Operator) -> Job:
    """Read-only discovery of application installations on the host of an existing source (runs as a worker job: SSH credentials stay in the worker)."""
    try:
        job = jobsvc.enqueue(s, source_id, kind="app_discovery", trigger="api", requested_by=p.name)
    except LookupError as e:
        raise HTTPException(404, "source not found") from e
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"the source is busy with another job ({e.job_id})") from e
    auth.audit(s, p.name, "application.discover", source_id, ip=auth.client_ip(request))
    return job


@router.get("/snapshots/{snap_id}/recovery-readiness")
def readiness(snap_id: str, s: DB, p: auth.Viewer) -> dict[str, Any]:
    snap = s.get(Snapshot, snap_id)
    if not snap:
        raise HTTPException(404, "snapshot not found")
    return appsvc.recovery_readiness(s, get_settings(), snap)


@router.post("/snapshots/{snap_id}/application-restore-test", response_model=JobOut, status_code=202)
def restore_test(snap_id: str, request: Request, s: DB, p: auth.Admin) -> Job:
    """Optional Level 3: restore the backup into an isolated GitLab on the configured restore host. Never touches production."""
    snap = s.get(Snapshot, snap_id)
    if not snap:
        raise HTTPException(404, "snapshot not found")
    src = s.get(Source, snap.source_id)
    cfg = SourceConfig.from_stored(src.config) if src else None
    if cfg is not None and cfg.application is not None and cfg.application.type == "postgresql_logical":
        pass  # runs in the isolated restore-db service of this installation: no extra host is needed
    elif cfg is None or cfg.application is None or getattr(cfg.application, "restore_verification", None) is None:
        raise HTTPException(409, "restore verification is not configured for this source (application.restore_verification); it is optional and has not been performed")
    if not snap.application:
        raise HTTPException(409, "this snapshot is not an application-aware backup")
    try:
        job = jobsvc.enqueue(s, snap.source_id, kind="app_restore_test", trigger="api", params={"snapshot_id": snap_id}, requested_by=p.name)
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"a job is already active for this source ({e.job_id})") from e
    auth.audit(s, p.name, "application.restore_test", snap_id, ip=auth.client_ip(request))
    return job

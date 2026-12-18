"""Backup Groups: components, schedule, runs, status."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from ...core.config import ID_RE, ScheduleConfig
from ...core.db import get_session
from ...models import BackupGroup, BackupGroupRun
from ...security import auth
from ...services import groups as gsvc

router = APIRouter(prefix="/groups", tags=["groups"])
DB = Annotated[Session, Depends(get_session)]


class ComponentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: str
    label: str | None = None
    role: str = "other"
    required: bool = True
    depends_on: list[str] = Field(default_factory=list, description="source ids of components that must succeed first")


class GroupIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str | None = None
    name: str = Field(min_length=1, max_length=200)
    description: str = ""
    server_id: str | None = None
    compose_project: str | None = None
    enabled: bool = True
    schedule: dict[str, Any] | None = None
    reuse_recent_minutes: int = Field(default=0, ge=0, le=7 * 24 * 60)
    components: list[ComponentIn] = Field(default_factory=list)


def _get(s: Session, gid: str) -> BackupGroup:
    g = s.get(BackupGroup, gid)
    if not g:
        raise HTTPException(404, "group not found")
    return g


def _schedule(raw: dict[str, Any] | None) -> dict[str, Any]:
    if not raw:
        return {}
    try:
        return ScheduleConfig.model_validate(raw).model_dump()
    except ValidationError as e:
        raise HTTPException(422, detail=e.errors(include_url=False, include_context=False, include_input=False)) from e


@router.get("")
def list_groups(s: DB, p: auth.Viewer) -> dict[str, Any]:
    return {"items": [gsvc.overview(s, g) for g in s.scalars(select(BackupGroup).order_by(BackupGroup.name))]}


@router.post("", status_code=201)
def create_group(body: GroupIn, request: Request, s: DB, p: auth.Admin) -> dict[str, Any]:
    gid = body.id or ""
    if not gid or not ID_RE.match(gid):
        raise HTTPException(422, "id is required and must match [a-z0-9][a-z0-9_-]*")
    if s.get(BackupGroup, gid):
        raise HTTPException(409, "group id already exists")
    g = gsvc.new_group(s, id_=gid, name=body.name, description=body.description, server_id=body.server_id, compose_project=body.compose_project, enabled=body.enabled,
                       schedule=_schedule(body.schedule), options={"reuse_recent_minutes": body.reuse_recent_minutes})  # fmt: skip
    try:
        gsvc.set_components(s, gid, [c.model_dump() for c in body.components])
    except gsvc.GroupError as e:
        raise HTTPException(422, str(e)) from e
    g.next_run_at = gsvc.next_run(g)
    auth.audit(s, p.name, "group.create", gid, {"components": len(body.components)}, auth.client_ip(request))
    s.flush()
    return gsvc.overview(s, g)


@router.get("/{group_id}")
def get_group(group_id: str, s: DB, p: auth.Viewer) -> dict[str, Any]:
    return gsvc.overview(s, _get(s, group_id))


@router.put("/{group_id}")
def update_group(group_id: str, body: GroupIn, request: Request, s: DB, p: auth.Admin) -> dict[str, Any]:
    g = _get(s, group_id)
    g.name, g.description, g.server_id, g.compose_project, g.enabled = body.name, body.description, body.server_id, body.compose_project, body.enabled
    g.schedule = _schedule(body.schedule)
    g.options = {**(g.options or {}), "reuse_recent_minutes": body.reuse_recent_minutes}
    try:
        gsvc.set_components(s, group_id, [c.model_dump() for c in body.components])
    except gsvc.GroupError as e:
        raise HTTPException(422, str(e)) from e
    g.next_run_at = gsvc.next_run(g)
    auth.audit(s, p.name, "group.update", group_id, {"components": len(body.components)}, auth.client_ip(request))
    s.flush()
    return gsvc.overview(s, g)


@router.delete("/{group_id}", status_code=204)
def delete_group(group_id: str, request: Request, s: DB, p: auth.Admin) -> None:
    """Deleting a group removes only the grouping: sources, jobs, snapshots and their retention are untouched."""
    g = _get(s, group_id)
    if s.scalar(select(BackupGroupRun.id).where(BackupGroupRun.group_id == group_id, BackupGroupRun.state == "RUNNING")):
        raise HTTPException(409, "a run of this group is in progress")
    for c in gsvc.components_of(s, group_id):
        s.delete(c)
    s.delete(g)
    auth.audit(s, p.name, "group.delete", group_id, ip=auth.client_ip(request))


@router.post("/{group_id}/run", status_code=202)
def run_group(group_id: str, request: Request, s: DB, p: auth.Operator) -> dict[str, Any]:
    g = _get(s, group_id)
    try:
        run = gsvc.start_run(s, g, trigger="manual", requested_by=p.name)
    except gsvc.GroupError as e:
        raise HTTPException(409, str(e)) from e
    auth.audit(s, p.name, "group.run", group_id, {"run": run.id}, auth.client_ip(request))
    return gsvc.run_out(run)


@router.post("/{group_id}/runs/{run_id}/retry", status_code=202)
def retry_run(group_id: str, run_id: str, request: Request, s: DB, p: auth.Operator) -> dict[str, Any]:
    """Retry a finished run: components that succeeded (and whose snapshot is still valid) are reused, only the others run again."""
    g = _get(s, group_id)
    prev = s.get(BackupGroupRun, run_id)
    if not prev or prev.group_id != group_id:
        raise HTTPException(404, "run not found")
    if prev.state == "RUNNING":
        raise HTTPException(409, "this run is still in progress")
    try:
        run = gsvc.start_run(s, g, trigger="retry", requested_by=p.name, retry_of=run_id)
    except gsvc.GroupError as e:
        raise HTTPException(409, str(e)) from e
    auth.audit(s, p.name, "group.retry", group_id, {"run": run.id, "of": run_id}, auth.client_ip(request))
    return gsvc.run_out(run)


@router.get("/{group_id}/runs")
def runs(group_id: str, s: DB, p: auth.Viewer, limit: int = 30) -> dict[str, Any]:
    _get(s, group_id)
    rows = s.scalars(select(BackupGroupRun).where(BackupGroupRun.group_id == group_id).order_by(BackupGroupRun.started_at.desc()).limit(min(max(limit, 1), 200)))
    return {"items": [gsvc.run_out(r) for r in rows]}

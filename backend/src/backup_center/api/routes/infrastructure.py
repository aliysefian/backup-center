"""Infrastructure: registered servers, Docker / Compose / PostgreSQL inventory, discovery, coverage."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...core.config import ID_RE, ServerPolicy
from ...core.db import get_session
from ...models import InfraDiscoveryRun, InfraResource, InfraServer, Job, Source
from ...schemas.api import JobOut
from ...security import auth
from ...services import coverage as covsvc
from ...services import infrastructure as infra
from ...services import jobs as jobsvc

router = APIRouter(prefix="/infrastructure", tags=["infrastructure"])
DB = Annotated[Session, Depends(get_session)]


class ServerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str | None = Field(default=None, description="defaults to the id of the connection source")
    name: str = Field(min_length=1, max_length=200)
    connection_source_id: str


class ServerPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    policy: dict[str, Any] | None = None
    discovery_scheduled: bool | None = None
    discovery_interval_hours: int | None = Field(default=None, ge=1, le=24 * 30)


class ResourcePatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    excluded: bool


def _server(s: Session, server_id: str) -> InfraServer:
    row = s.get(InfraServer, server_id)
    if not row:
        raise HTTPException(404, "server not found")
    return row


def _out(s: Session, row: InfraServer) -> dict[str, Any]:
    counts = dict(s.execute(select(InfraResource.kind, func.count()).where(InfraResource.server_id == row.id, InfraResource.status == "present").group_by(InfraResource.kind)).all())
    missing = s.scalar(select(func.count()).select_from(InfraResource).where(InfraResource.server_id == row.id, InfraResource.status == "missing")) or 0
    src = s.get(Source, row.connection_source_id)
    ssh = (src.config or {}).get("ssh", {}) if src else {}
    return {
        "id": row.id, "name": row.name, "connection_source_id": row.connection_source_id, "host": ssh.get("host"), "port": ssh.get("port"), "username": ssh.get("username"),
        "policy": row.policy or {}, "discovery": row.discovery or {}, "last_discovery_at": row.last_discovery_at, "last_discovery_status": row.last_discovery_status,
        "counts": {k: int(v) for k, v in counts.items()}, "missing": int(missing),
    }  # fmt: skip


@router.get("/servers")
def list_servers(s: DB, p: auth.Viewer) -> dict[str, Any]:
    return {"items": [_out(s, r) for r in s.scalars(select(InfraServer).order_by(InfraServer.name))]}


@router.post("/servers", status_code=201)
def register_server(body: ServerIn, request: Request, s: DB, p: auth.Admin) -> dict[str, Any]:
    """Register a server by naming an existing source whose SSH settings (user, key, pinned host key) are used for discovery."""
    if not s.get(Source, body.connection_source_id):
        raise HTTPException(422, "connection_source_id is not a registered source")
    sid = body.id or body.connection_source_id
    if not ID_RE.match(sid):
        raise HTTPException(422, "id must match [a-z0-9][a-z0-9_-]*")
    if s.get(InfraServer, sid):
        raise HTTPException(409, "server id already exists")
    row = infra.ensure_server(s, sid, body.name, body.connection_source_id)
    auth.audit(s, p.name, "infra.server.register", sid, {"connection_source_id": body.connection_source_id}, auth.client_ip(request))
    return _out(s, row)


@router.patch("/servers/{server_id}")
def patch_server(server_id: str, body: ServerPatch, request: Request, s: DB, p: auth.Admin) -> dict[str, Any]:
    row = _server(s, server_id)
    if body.name is not None:
        row.name = body.name
    if body.policy is not None:
        try:
            row.policy = ServerPolicy.model_validate(body.policy).model_dump(exclude_none=True)
        except ValidationError as e:
            raise HTTPException(422, detail=e.errors(include_url=False, include_context=False, include_input=False)) from e
    disc = dict(row.discovery or {})
    if body.discovery_scheduled is not None:
        disc["scheduled"] = body.discovery_scheduled
    if body.discovery_interval_hours is not None:
        disc["interval_hours"] = body.discovery_interval_hours
    row.discovery = disc
    auth.audit(s, p.name, "infra.server.update", server_id, {"policy": body.policy is not None}, auth.client_ip(request))
    return _out(s, row)


@router.post("/servers/{server_id}/discover", response_model=JobOut, status_code=202)
def discover(server_id: str, request: Request, s: DB, p: auth.Operator) -> Job:
    """Start read-only Docker discovery (a worker job on the connection source; it may run while a backup of that source runs)."""
    row = _server(s, server_id)
    conn = s.get(Source, row.connection_source_id)
    if conn is not None and (conn.config or {}).get("ssh", {}).get("mode", "ssh") != "ssh":
        raise HTTPException(409, "this server uses Read-only Backup Export: Docker discovery needs remote commands and is not available; use /export/servers/{id}/discover")
    try:
        job = jobsvc.enqueue(s, row.connection_source_id, kind="infra_discovery", trigger="api", params={"server_id": server_id}, requested_by=p.name)
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"a discovery is already running ({e.job_id})") from e
    auth.audit(s, p.name, "infra.discover", server_id, {"job": job.id}, auth.client_ip(request))
    return job


@router.get("/servers/{server_id}/runs")
def runs(server_id: str, s: DB, p: auth.Viewer, limit: int = 20) -> dict[str, Any]:
    _server(s, server_id)
    rows = s.scalars(select(InfraDiscoveryRun).where(InfraDiscoveryRun.server_id == server_id).order_by(InfraDiscoveryRun.started_at.desc()).limit(min(max(limit, 1), 100))).all()
    return {"items": [{"id": r.id, "job_id": r.job_id, "status": r.status, "started_at": r.started_at, "finished_at": r.finished_at, "counts": ((r.summary or {}).get("diff") or {}).get("counts"),
                       "diff": (r.summary or {}).get("diff"), "warnings": (r.summary or {}).get("warnings", []), "error": r.error} for r in rows]}  # fmt: skip


@router.get("/servers/{server_id}/tree")
def tree(server_id: str, s: DB, p: auth.Viewer, include_missing: bool = True) -> dict[str, Any]:
    _server(s, server_id)
    return infra.tree(s, server_id, include_missing=include_missing)


@router.get("/servers/{server_id}/coverage")
def coverage(server_id: str, s: DB, p: auth.Viewer) -> dict[str, Any]:
    """Per-resource backup coverage computed from the real source configuration (never from names)."""
    _server(s, server_id)
    return covsvc.evaluate(s, server_id)


@router.get("/summary")
def summary(s: DB, p: auth.Viewer) -> dict[str, Any]:
    """Totals over all registered servers (what the Infrastructure dashboard shows)."""
    servers = list(s.scalars(select(InfraServer)))
    per: list[dict[str, Any]] = [covsvc.evaluate(s, x.id)["summary"] | {"name": x.name, "last_discovery_at": x.last_discovery_at, "last_discovery_status": x.last_discovery_status} for x in servers]
    keys = ("compose_projects", "postgres_instances", "databases", "protected_databases", "unprotected_databases", "excluded_databases", "partially_protected_projects", "stale_backups", "restore_verified_backups")
    total: dict[str, Any] = {k: sum(int(x[k]) for x in per) for k in keys}
    total["registered_servers"] = len(servers)
    total["failed_sources"] = sorted({sid for x in per for sid in x["failed_sources"]})
    denom = total["databases"] - total["excluded_databases"]
    total["database_coverage_percent"] = round(100 * total["protected_databases"] / denom, 1) if denom > 0 else None
    return {"totals": total, "servers": per, "definition": "coverage % = protected / (all - excluded - not applicable); intentionally excluded resources are not failures"}


@router.get("/resources/{resource_id}/postgres")
def postgres_instance(resource_id: str, s: DB, p: auth.Viewer) -> dict[str, Any]:
    """PostgreSQL instance details: version, databases with size / owner / coverage / last backup, and backup duration and size trends."""
    from ...models import Job, Snapshot

    r = s.get(InfraResource, resource_id)
    if not r or r.kind != infra.KIND_PG:
        raise HTTPException(404, "PostgreSQL instance not found")
    cov = covsvc.evaluate(s, r.server_id)["resources"]
    dbs = list(s.scalars(select(InfraResource).where(InfraResource.server_id == r.server_id, InfraResource.parent_key == r.key, InfraResource.kind == infra.KIND_DB).order_by(InfraResource.name)))
    rows = [{"id": d.id, "name": d.name, "status": d.status, "excluded": d.excluded, **infra.pg_section(d), "coverage": cov.get(d.key)} for d in dbs]
    covering = sorted({b["source_id"] for x in rows for b in (x["coverage"] or {}).get("by", []) if b["kind"] == "postgresql_logical"})
    trend = []
    for sid in covering:
        for sn in s.scalars(select(Snapshot).where(Snapshot.source_id == sid, Snapshot.status != "expired").order_by(Snapshot.created_at.desc()).limit(14)):
            j = s.get(Job, sn.job_id)
            trend.append({"source_id": sid, "snapshot_id": sn.id, "at": sn.created_at, "size_bytes": sn.logical_size, "duration_s": round((j.finished_at - j.started_at).total_seconds(), 1) if j and j.finished_at and j.started_at else None,
                          "verification_class": sn.verification_class, "partial": bool((sn.application or {}).get("partial"))})  # fmt: skip
    nxt = [x for x in (s.get(Source, sid) for sid in covering) if x and x.next_run_at]
    last_ok = max((t["at"] for t in trend if not t["partial"]), default=None)
    d = (r.attrs or {}).get(infra.DOCKER) or {}
    return {
        "id": r.id, "key": r.key, "server_id": r.server_id, "name": r.name, "status": r.status, "container": d.get("container"), "compose": d.get("compose"), "state": d.get("state"),
        "pg": infra.pg_section(r), "signals": d.get("signals"), "tools": d.get("tools"), "coverage": cov.get(r.key), "databases": rows,
        "totals": {"databases": len(rows), "size_bytes": sum(int(x.get("size_bytes") or 0) for x in rows), "protected": sum(1 for x in rows if (x["coverage"] or {}).get("status") == "protected")},
        "sources": covering, "last_successful_backup": last_ok, "next_run_at": min((x.next_run_at for x in nxt if x.next_run_at is not None), default=None), "trend": sorted(trend, key=lambda t: t["at"]),
    }  # fmt: skip


@router.patch("/resources/{resource_id}")
def patch_resource(resource_id: str, body: ResourcePatch, request: Request, s: DB, p: auth.Admin) -> dict[str, Any]:
    """Mark a resource as intentionally not backed up (shown as Excluded, never counted as a failure)."""
    r = s.get(InfraResource, resource_id)
    if not r:
        raise HTTPException(404, "resource not found")
    r.excluded = body.excluded
    auth.audit(s, p.name, "infra.resource.exclude" if body.excluded else "infra.resource.include", r.key, {"server": r.server_id}, auth.client_ip(request))
    return {"id": r.id, "key": r.key, "excluded": r.excluded}


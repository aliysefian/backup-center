from __future__ import annotations

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ...core.config import SourceConfig, get_settings
from ...core.db import get_session
from ...models import Job, Snapshot, Source
from ...providers.ssh.client import scan_host_key
from ...schemas.api import JobOut, SourceIn, SourceOut
from ...security import auth
from ...services import coverage as coveragesvc
from ...services import jobs as jobsvc
from ...services import setup_check as setupsvc
from ...services import sources as srcsvc

router = APIRouter(tags=["sources"])
DB = Annotated[Session, Depends(get_session)]


def to_out(s: Session, src: Source) -> SourceOut:
    cfg = SourceConfig.from_stored(src.config)
    last = s.scalar(select(func.max(Snapshot.created_at)).where(Snapshot.source_id == src.id, Snapshot.status != "expired"))
    return SourceOut(
        id=src.id, name=src.name, enabled=src.enabled, revision=src.revision, config=cfg.model_dump(mode="json"), health=src.health,
        health_detail=src.health_detail, health_checked_at=src.health_checked_at, next_run_at=src.next_run_at, last_verified_at=last,
        secrets=srcsvc.secret_flags(cfg),
    )  # fmt: skip


def _build(body: SourceIn, existing: Source | None, forced_id: str | None) -> SourceConfig:
    raw = body.config
    if forced_id:
        raw["id"] = forced_id
    ssh = raw.setdefault("ssh", {})
    pg = raw.get("postgresql")
    app_pg = raw.get("application") if isinstance(raw.get("application"), dict) and raw["application"].get("type") == "postgresql_logical" else None
    if existing:
        # secret file locations are never client-controlled: keep what is stored (or what an upload replaces below)
        old = existing.config
        ssh["private_key_path"] = old["ssh"]["private_key_path"]
        ssh["known_hosts_path"] = old["ssh"]["known_hosts_path"]
        if pg is not None:
            pg["password_file"] = (old.get("postgresql") or {}).get("password_file")
        if app_pg is not None:
            app_pg["password_file"] = (old.get("application") or {}).get("password_file")
        raw.setdefault("consistency", old.get("consistency", {}))
        # hook commands run on production: only a stored value (or an administrator re-submitting) is accepted
    else:
        st = get_settings()
        allowed = (st.secrets_dir / "sources", st.data_dir / "secrets")
        for container, key in ((ssh, "private_key_path"), (ssh, "known_hosts_path"), (pg or {}, "password_file"), (app_pg or {}, "password_file")):
            val = container.get(key)
            if val and not any(Path(val).resolve().is_relative_to(a.resolve()) for a in allowed):
                raise HTTPException(422, f"{key} must live under {allowed[0]} or be uploaded through the API")
    ssh.setdefault("private_key_path", "/nonexistent")
    ssh.setdefault("known_hosts_path", "/nonexistent")
    sid = raw.get("id", "")
    try:
        if sid and (body.private_key or body.known_hosts or body.postgres_password is not None):  # the password applies to `postgresql` and to postgresql_logical sources
            raw = srcsvc.store_secrets(get_settings(), sid, raw, private_key=body.private_key, known_hosts=body.known_hosts, pg_password=body.postgres_password)
        return SourceConfig.model_validate(raw)
    except srcsvc.SecretError as e:
        raise HTTPException(422, str(e)) from e
    except ValidationError as e:
        raise HTTPException(422, detail=e.errors(include_url=False, include_context=False, include_input=False)) from e


@router.get("/sources", response_model=list[SourceOut])
def list_sources(s: DB, p: auth.Viewer) -> list[SourceOut]:
    return [to_out(s, x) for x in s.scalars(select(Source).order_by(Source.name))]


@router.post("/sources", response_model=SourceOut, status_code=201)
def create_source(body: SourceIn, request: Request, s: DB, p: auth.Admin, allow_duplicate: bool = False) -> SourceOut:
    cfg = _build(body, None, None)
    if s.get(Source, cfg.id):
        raise HTTPException(409, "source id already exists")
    if not allow_duplicate and (dups := coveragesvc.find_duplicates(s, cfg)):
        raise HTTPException(409, f"another PostgreSQL logical source already backs up the same database(s) of this instance: {dups[0]['name']} ({', '.join(dups[0]['databases']) or 'auto-include'}); remove them from one source or repeat with allow_duplicate=true")
    src, _ = srcsvc.upsert_source(s, cfg, p.name)
    auth.audit(s, p.name, "source.create", cfg.id, {"revision": 1}, auth.client_ip(request))
    s.flush()
    return to_out(s, src)


@router.get("/sources/{source_id}", response_model=SourceOut)
def get_source(source_id: str, s: DB, p: auth.Viewer) -> SourceOut:
    src = s.get(Source, source_id)
    if not src:
        raise HTTPException(404, "source not found")
    return to_out(s, src)


@router.put("/sources/{source_id}", response_model=SourceOut)
def update_source(source_id: str, body: SourceIn, request: Request, s: DB, p: auth.Admin) -> SourceOut:
    existing = s.get(Source, source_id)
    if not existing:
        raise HTTPException(404, "source not found")
    cfg = _build(body, existing, source_id)
    src, _ = srcsvc.upsert_source(s, cfg, p.name)
    auth.audit(s, p.name, "source.update", source_id, {"revision": src.revision, "secrets_changed": bool(body.private_key or body.known_hosts or body.postgres_password is not None)}, auth.client_ip(request))
    s.flush()
    return to_out(s, src)


@router.delete("/sources/{source_id}", status_code=204)
def delete_source(source_id: str, request: Request, s: DB, p: auth.Admin) -> None:
    src = s.get(Source, source_id)
    if not src:
        raise HTTPException(404, "source not found")
    from ...models import BackupGroupComponent

    if s.scalar(select(BackupGroupComponent.id).where(BackupGroupComponent.source_id == source_id)):
        raise HTTPException(409, "the source is a component of a backup group; remove it from the group first")
    if not srcsvc.can_delete(s, source_id):
        raise HTTPException(409, "source has jobs or snapshots; disable it instead (history and backups are kept)")
    srcsvc.delete_source_row(s, source_id)
    auth.audit(s, p.name, "source.delete", source_id, ip=auth.client_ip(request))


@router.post("/sources/{source_id}/test", response_model=JobOut, status_code=202)
def test_source(source_id: str, request: Request, s: DB, p: auth.Operator) -> Job:
    """Connection test: runs as a (short) worker job so production credentials stay in the worker."""
    try:
        job = jobsvc.enqueue(s, source_id, kind="connection_test", trigger="api", requested_by=p.name)
    except LookupError as e:
        raise HTTPException(404, "source not found") from e
    auth.audit(s, p.name, "source.test", source_id, ip=auth.client_ip(request))
    return job


@router.post("/sources/{source_id}/preview", response_model=JobOut, status_code=202)
def preview_source(source_id: str, request: Request, s: DB, p: auth.Operator) -> Job:
    """Read-only coverage preview as a worker job: files and databases a backup would capture, and what excludes would hide."""
    try:
        job = jobsvc.enqueue(s, source_id, kind="source_preview", trigger="api", requested_by=p.name)
    except LookupError as e:
        raise HTTPException(404, "source not found") from e
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, "the source is busy with another job") from e
    auth.audit(s, p.name, "source.preview", source_id, ip=auth.client_ip(request))
    return job


@router.get("/sources/{source_id}/setup")
def source_setup_status(source_id: str, s: DB, p: auth.Viewer) -> dict:
    src = s.get(Source, source_id)
    if not src:
        raise HTTPException(404, "source not found")
    return setupsvc.source_setup(s, src)


@router.post("/sources/{source_id}/coverage/confirm")
def confirm_source_coverage(source_id: str, request: Request, s: DB, p: auth.Operator) -> dict:
    src = s.get(Source, source_id)
    if not src:
        raise HTTPException(404, "source not found")
    try:
        value = setupsvc.confirm_coverage(s, src, p.name)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    auth.audit(s, p.name, "source.coverage.confirm", source_id, {"revision": src.revision}, auth.client_ip(request))
    return value


@router.post("/sources/discover-host-key")
def discover_host_key(body: dict, s: DB, p: auth.Admin) -> dict:
    """Return the host key fingerprints offered by a server. The admin must compare them out-of-band before
    submitting them as `known_hosts` - nothing is trusted automatically."""
    host, port = str(body.get("host", "")), int(body.get("port", 22))
    from ...core.config import HOST_RE

    if not HOST_RE.match(host) or host.startswith("-") or not 1 <= port <= 65535:
        raise HTTPException(422, "invalid host")
    keys = scan_host_key(host, port)
    if not keys:
        raise HTTPException(502, "could not retrieve host keys")
    return {"host": host, "port": port, "keys": keys}


@router.post("/sources/{source_id}/run", response_model=JobOut, status_code=202)
def run_backup(source_id: str, request: Request, s: DB, p: auth.Operator) -> Job:
    src = s.get(Source, source_id)
    if not src:
        raise HTTPException(404, "source not found")
    try:
        job = jobsvc.enqueue(s, source_id, trigger="manual", requested_by=p.name)
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"a job is already active for this source ({e.job_id}, {e.state})") from e
    auth.audit(s, p.name, "backup.run", source_id, {"job": job.id}, auth.client_ip(request))
    return job

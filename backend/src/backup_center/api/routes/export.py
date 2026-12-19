"""Read-only Backup Export: servers, setup (keys, host key approval, proposed configuration), published-export catalog, migration state.

Nothing here can run a command on a production server or trigger a backup there: the production server generates its own exports; these
endpoints only register it, read what it published, and import completed exports.
"""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from ...core.config import ID_RE, ExportImportConfig, SourceConfig, get_settings
from ...core.db import get_session
from ...models import (
    ACTIVE_STATES,
    ApplicationExecution,
    BackupGroupComponent,
    ExportCatalog,
    ExportStatus,
    InfraServer,
    Job,
    JobEvent,
    JobResource,
    JobTransition,
    Snapshot,
    Source,
)
from ...providers.ssh.client import scan_host_key, write_known_hosts
from ...schemas.api import JobOut
from ...security import auth
from ...services import export as exportsvc
from ...services import export_setup as setup
from ...services import infrastructure as infra
from ...services import jobs as jobsvc
from ...services.sources import delete_source_row, secret_dir, store_secrets, upsert_source

router = APIRouter(prefix="/export", tags=["read-only export"])
DB = Annotated[Session, Depends(get_session)]


class ServerIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=200)
    host: str = Field(min_length=1, max_length=253)
    port: int = Field(default=22, ge=1, le=65535)
    username: str = Field(default="backup-export", min_length=1, max_length=32)
    production_server_id: str | None = Field(default=None, description="the server_id of /etc/backup-export/config.yaml; defaults to the id")
    discovery_interval_minutes: int = Field(default=30, ge=5, le=1440)
    allowed_from: str | None = Field(default=None, description="address or CIDR to pin the key to (from= in authorized_keys)")


class ApproveIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    fingerprint: str = Field(pattern=r"^SHA256:[A-Za-z0-9+/=]{20,60}$", description="the host key fingerprint YOU read on the production server")
    replace: bool = False


class ConfigIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    postgresql: list[dict[str, Any]] = []
    gitlab: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []


class SourcesIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    export_source_ids: list[str] = Field(min_length=1, max_length=50)
    expected_interval_hours: int | None = Field(default=None, ge=1, le=24 * 90)


class MigrationIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    recovery_validated: bool | None = None
    admin_approved: bool | None = None
    legacy_credentials_revoked: bool | None = None


def _hub(s: Session, server_id: str) -> tuple[InfraServer, Source, SourceConfig]:
    srv = s.get(InfraServer, server_id)
    if not srv:
        raise HTTPException(404, "server not found")
    src = s.get(Source, srv.connection_source_id)
    if not src:
        raise HTTPException(404, "connection source missing")
    cfg = SourceConfig.from_stored(src.config)
    if cfg.ssh.mode != "read_only_export":
        raise HTTPException(409, "this server uses the standard SSH connection mode")
    return srv, src, cfg


def _app(cfg: SourceConfig) -> ExportImportConfig:
    app = exportsvc.export_app(cfg)
    assert app is not None
    return app


def _sources_of(s: Session, server_id: str, host: str) -> list[tuple[Source, SourceConfig]]:
    out = []
    for src in s.scalars(select(Source).order_by(Source.id)).all():
        try:
            c = SourceConfig.from_stored(src.config)
        except ValueError:
            continue
        a = exportsvc.export_app(c)
        if a is not None and a.export_source_id and c.ssh.host == host and (a.server_id or "") == (_hub_server(s, server_id) or ""):
            out.append((src, c))
    return out


def _hub_server(s: Session, server_id: str) -> str | None:
    srv = s.get(InfraServer, server_id)
    src = s.get(Source, srv.connection_source_id) if srv else None
    a = exportsvc.export_app(SourceConfig.from_stored(src.config)) if src else None
    return a.server_id if a else None


def _source_summary(s: Session, src: Source, cfg: SourceConfig) -> dict[str, Any]:
    app = _app(cfg)
    ev = exportsvc.evaluate(s, src.id, cfg)
    last = s.scalars(select(Snapshot).where(Snapshot.source_id == src.id).order_by(Snapshot.created_at.desc())).first()
    last_job = s.scalars(select(Job).where(Job.source_id == src.id, Job.kind == "backup").order_by(Job.created_at.desc())).first()
    rows = s.scalars(select(ExportCatalog).where(ExportCatalog.source_id == src.id).order_by(ExportCatalog.export_id.desc()).limit(1)).all()
    return {
        "source_id": src.id, "name": src.name, "enabled": src.enabled, "export_source_id": app.export_source_id, "provider": app.export_provider,
        "evaluation": ev.as_dict(),
        "latest_export": {"export_id": rows[0].export_id, "completed_at": rows[0].completed_at, "size_bytes": rows[0].size_bytes, "state": rows[0].state} if rows else None,
        "last_snapshot": {"id": last.id, "created_at": last.created_at, "size_bytes": last.logical_size, "consistency_class": last.consistency_class, "verification_class": last.verification_class} if last else None,
        "last_job": {"id": last_job.id, "state": last_job.state, "created_at": last_job.created_at} if last_job else None,
    }  # fmt: skip


def _server_out(s: Session, srv: InfraServer, src: Source, cfg: SourceConfig) -> dict[str, Any]:
    st = s.get(ExportStatus, src.id)
    app = _app(cfg)
    kh = Path(cfg.ssh.known_hosts_path)
    return {
        "id": srv.id, "name": srv.name, "connection_mode": "READ_ONLY_EXPORT", "connection_source_id": src.id, "host": cfg.ssh.host, "port": cfg.ssh.port, "username": cfg.ssh.username,
        "production_server_id": app.server_id, "discovery_interval_minutes": app.discovery_interval_minutes, "host_key_approved": kh.is_file() and kh.stat().st_size > 0,
        "key_fingerprint": _fp(cfg),
        "connection": {"last_connect_at": st.last_connect_at if st else None, "last_connect_ok": st.last_connect_ok if st else None, "error": st.last_connect_error if st else None, "host_key_state": st.host_key_state if st else "unknown"},
        "reported": {"status_fetched_at": st.status_fetched_at if st else None, "status_generated_at": st.status_generated_at if st else None, "note": "what the production server REPORTED when it last published its status; not live health"},
        "created_at": srv.created_at,
    }  # fmt: skip


def _fp(cfg: SourceConfig) -> str | None:
    try:
        return setup.fingerprint(setup.public_from_private(cfg.ssh.private_key_path))
    except (setup.SetupError, OSError):
        return None


# ------------------------------------------------------------------------------------------------ servers
@router.get("/servers")
def list_servers(s: DB, p: auth.Viewer) -> dict[str, Any]:
    out = []
    for srv in s.scalars(select(InfraServer).order_by(InfraServer.name)).all():
        src = s.get(Source, srv.connection_source_id)
        if not src:
            continue
        try:
            cfg = SourceConfig.from_stored(src.config)
        except ValueError:
            continue
        if cfg.ssh.mode != "read_only_export":
            continue
        d = _server_out(s, srv, src, cfg)
        d["sources"] = [_source_summary(s, x, c) for x, c in _sources_of(s, srv.id, cfg.ssh.host)]
        out.append(d)
    return {"items": out, "security_note": "Standard SSH servers keep an unrestricted command channel. Read-only Backup Export is recommended for security-sensitive production servers."}


@router.post("/servers", status_code=201)
def register_server(body: ServerIn, request: Request, s: DB, p: auth.Admin) -> dict[str, Any]:
    if not ID_RE.match(body.id):
        raise HTTPException(422, "id must match [a-z0-9][a-z0-9_-]*")
    hub_id = f"{body.id}-export"
    clash = (f"an Infrastructure server with the id '{body.id}'" if s.get(InfraServer, body.id) else f"a source with the id '{hub_id}'" if s.get(Source, hub_id) else None)
    if clash:
        # typically the same host registered the old way, or an earlier setup that was never finished: say what collides and offer a free id
        free = next((c for c in (f"{body.id}-ro", f"{body.id}-export", f"{body.id}-ro2") if not s.get(InfraServer, c) and not s.get(Source, f"{c}-export")), None)
        raise HTTPException(409, f"{clash} already exists. Choose another id" + (f" (for example '{free}')" if free else "") + ", or retire/delete the existing one first. The old way keeps working under its own id.")
    st = get_settings()
    priv, pub, fp = setup.generate_keypair(body.id)  # one key pair per server, generated here and never shared
    sd = st.data_dir / "secrets" / hub_id  # not created until the configuration is known to be valid
    raw = {"id": hub_id, "name": f"{body.name} (read-only export)", "enabled": True,
           "ssh": {"host": body.host, "port": body.port, "username": body.username, "private_key_path": str(sd / "ssh_key"), "known_hosts_path": str(sd / "known_hosts"), "mode": "read_only_export", "strict_host_key_checking": True},
           "application": {"type": "export_import", "server_id": body.production_server_id or body.id, "discovery_interval_minutes": body.discovery_interval_minutes}, "schedule": {"enabled": False}}  # fmt: skip
    try:
        SourceConfig.model_validate(raw)  # validate BEFORE any key or file is written
    except ValidationError as e:
        raise HTTPException(422, "; ".join(f"{'.'.join(map(str, x['loc']))}: {x['msg']}" for x in e.errors()[:3])) from e
    cfg = SourceConfig.model_validate(store_secrets(st, hub_id, raw, private_key=priv, known_hosts=None, pg_password=None))
    upsert_source(s, cfg, p.name)
    infra.ensure_server(s, body.id, body.name, hub_id).discovery = {"scheduled": False, "interval_hours": 24, "mode": "read_only_export"}
    auth.audit(s, p.name, "export.server.register", body.id, {"host": body.host, "fingerprint": fp}, auth.client_ip(request))
    s.flush()
    return {"server_id": body.id, "connection_source_id": hub_id, "public_key": pub, "key_fingerprint": fp, "authorized_keys_line": setup.authorized_keys_line(pub, body.allowed_from),
            "steps": setup.install_steps(body.id, body.host, pub, fp)}  # fmt: skip


@router.get("/servers/{server_id}")
def get_server(server_id: str, s: DB, p: auth.Viewer) -> dict[str, Any]:
    srv, src, cfg = _hub(s, server_id)
    d = _server_out(s, srv, src, cfg)
    st = s.get(ExportStatus, src.id)
    d["inventory"] = (st.inventory if st else {}) or {}
    d["schedules"] = (st.schedules if st else {}) or {}
    d["health"] = (st.health if st else {}) or {}
    d["sources"] = [_source_summary(s, x, c) for x, c in _sources_of(s, srv.id, cfg.ssh.host)]
    imported = {x["export_source_id"] for x in d["sources"]}
    d["unimported_sources"] = [x for x in (d["inventory"].get("sources") or []) if isinstance(x, dict) and x.get("id") not in imported]
    d["coverage"] = coverage_for(s, d)
    return d


def coverage_for(s: Session, d: dict[str, Any]) -> dict[str, Any]:
    """Distinguishes what the production server says it is configured to export, what Backup Center has confirmed by importing, and what is unknown."""
    rows = []
    by_id = {x["export_source_id"]: x for x in d["sources"]}
    for inv in d["inventory"].get("sources") or []:
        if not isinstance(inv, dict):
            continue
        mine = by_id.get(inv.get("id"))
        if mine is None:
            status = "configured_not_imported"
        else:
            ev = mine["evaluation"]
            status = ("confirmed" if ev["generation"] == "ok" and mine["last_snapshot"] else "stale" if ev["generation"] == "overdue" else "unknown" if ev["generation"] == "unknown" else "failing" if ev["generation"] == "failed_reported" else "not_imported_yet")
        rows.append({"export_source_id": inv.get("id"), "provider": inv.get("provider"), "reported_enabled": inv.get("enabled"), "status": status, "source_id": mine["source_id"] if mine else None})
    return {"sources": rows, "infrastructure": "unknown", "note": "Read-only Export does not discover Docker infrastructure. 'configured' comes from the server's own published inventory; only 'confirmed' means an export was actually imported and is fresh."}


@router.get("/servers/{server_id}/setup")
def get_setup(server_id: str, s: DB, p: auth.Admin) -> dict[str, Any]:
    srv, src, cfg = _hub(s, server_id)
    pub = setup.public_from_private(cfg.ssh.private_key_path)
    fp = setup.fingerprint(pub)
    return {"public_key": pub, "key_fingerprint": fp, "authorized_keys_line": setup.authorized_keys_line(pub), "steps": setup.install_steps(server_id, cfg.ssh.host, pub, fp), "host_key_approved": Path(cfg.ssh.known_hosts_path).is_file()}


@router.post("/servers/{server_id}/config-template")
def config_template(server_id: str, body: ConfigIn, s: DB, p: auth.Admin) -> dict[str, str]:
    """A PROPOSED /etc/backup-export/config.yaml for the administrator to review and install by hand. Nothing is sent to the server."""
    srv, src, cfg = _hub(s, server_id)
    try:
        return {"yaml": setup.render_config(_app(cfg).server_id or server_id, postgresql=body.postgresql, gitlab=body.gitlab, files=body.files)}
    except setup.SetupError as e:
        raise HTTPException(422, str(e)) from e


@router.post("/servers/{server_id}/hostkey/scan")
def hostkey_scan(server_id: str, s: DB, p: auth.Admin) -> dict[str, Any]:
    """ssh-keyscan from Backup Center. The result is NOT trusted until an administrator compares the fingerprint on the server and approves it."""
    srv, src, cfg = _hub(s, server_id)
    keys = scan_host_key(cfg.ssh.host, cfg.ssh.port)
    return {"keys": [{"type": k["type"], "fingerprint": k["fingerprint"]} for k in keys], "approved": Path(cfg.ssh.known_hosts_path).is_file(),
            "how_to_verify": "On the production server run: ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub and compare the fingerprint character by character."}  # fmt: skip


@router.post("/servers/{server_id}/hostkey/approve")
def hostkey_approve(server_id: str, body: ApproveIn, request: Request, s: DB, p: auth.Admin) -> dict[str, Any]:
    srv, src, cfg = _hub(s, server_id)
    kh = Path(cfg.ssh.known_hosts_path)
    if kh.is_file() and kh.stat().st_size > 0 and not body.replace:
        raise HTTPException(409, "a host key is already approved: a different key is a security event; pass replace=true only after you verified the change on the server")
    keys = scan_host_key(cfg.ssh.host, cfg.ssh.port)
    match = [k for k in keys if k["fingerprint"] == body.fingerprint]
    if not match:
        raise HTTPException(409, f"the server presented {[k['fingerprint'] for k in keys] or 'no host key'}, not the fingerprint you approved: nothing was trusted")
    write_known_hosts(kh, [match[0]["known_hosts_line"]])
    with_ = s.get(ExportStatus, src.id)
    if with_:
        with_.host_key_state = "unknown"
    auth.audit(s, p.name, "export.hostkey.approve", server_id, {"fingerprint": body.fingerprint, "replaced": body.replace}, auth.client_ip(request))
    return {"approved": True, "fingerprint": body.fingerprint}


@router.post("/servers/{server_id}/discover", response_model=JobOut, status_code=202)
def discover(server_id: str, request: Request, s: DB, p: auth.Operator) -> Job:
    """Read-only: lists the published exports and reads the server's own status documents over SFTP."""
    srv, src, cfg = _hub(s, server_id)
    try:
        job = jobsvc.enqueue(s, src.id, kind="export_discovery", trigger="api", params={"server_id": server_id}, requested_by=p.name)
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"a job is already active ({e.job_id})") from e
    auth.audit(s, p.name, "export.discover", server_id, {"job": job.id}, auth.client_ip(request))
    return job


@router.post("/servers/{server_id}/test", response_model=JobOut, status_code=202)
def test_connection(server_id: str, request: Request, s: DB, p: auth.Operator) -> Job:
    srv, src, cfg = _hub(s, server_id)
    job = jobsvc.enqueue(s, src.id, kind="connection_test", trigger="api", params={}, requested_by=p.name)
    auth.audit(s, p.name, "export.test", server_id, {"job": job.id}, auth.client_ip(request))
    return job


@router.post("/servers/{server_id}/sources", status_code=201)
def create_sources(server_id: str, body: SourcesIn, request: Request, s: DB, p: auth.Admin) -> dict[str, Any]:
    """Creates one import source per export source the server REPORTS in its inventory. It is the same source type for every provider: an import."""
    srv, hub, hcfg = _hub(s, server_id)
    st = s.get(ExportStatus, hub.id)
    inv = {x.get("id"): x for x in ((st.inventory if st else {}) or {}).get("sources", []) if isinstance(x, dict)}
    created, existing = [], []
    stt = get_settings()
    for eid in body.export_source_ids:
        if not isinstance(eid, str) or not ID_RE.match(eid):  # the inventory is the server's own text: never build a path from an unchecked id
            raise HTTPException(422, "invalid export source id")
        entry = inv.get(eid)
        if entry is None:
            raise HTTPException(422, f"{eid!r} is not in the inventory the server published (run a discovery first)")
        if entry.get("provider") not in ("postgresql_logical", "gitlab", "files"):
            raise HTTPException(422, f"{eid!r}: unsupported provider {entry.get('provider')!r}")
        sid = f"{server_id}-{eid}"[:63]
        if s.get(Source, sid):
            existing.append(sid)
            continue
        reported = next((x.get("expected_interval_hours") for x in ((st.schedules if st else {}) or {}).get("sources", []) if isinstance(x, dict) and x.get("id") == eid), None)
        interval = body.expected_interval_hours or (reported if isinstance(reported, int) and not isinstance(reported, bool) and 1 <= reported <= 2160 else 24)
        sd = secret_dir(stt, sid)
        for name in ("ssh_key", "known_hosts"):
            src_file = Path(hub.config["ssh"]["private_key_path" if name == "ssh_key" else "known_hosts_path"])
            if src_file.is_file():
                shutil.copyfile(src_file, sd / name)
                (sd / name).chmod(0o600)
        raw = {"id": sid, "name": f"{srv.name}: {eid}", "enabled": True,
               "ssh": {**hub.config["ssh"], "private_key_path": str(sd / "ssh_key"), "known_hosts_path": str(sd / "known_hosts")},
               "application": {"type": "export_import", "export_source_id": eid, "export_provider": entry.get("provider"), "server_id": _app(hcfg).server_id, "expected_interval_hours": int(interval),
                               "discovery_interval_minutes": _app(hcfg).discovery_interval_minutes},
               "schedule": {"enabled": False}, "objectives": {"rpo_hours": int(interval * 1.5) + 1}}  # fmt: skip
        upsert_source(s, SourceConfig.model_validate(raw), p.name)
        created.append(sid)
    auth.audit(s, p.name, "export.sources.create", server_id, {"created": created}, auth.client_ip(request))
    return {"created": created, "already_existed": existing}


# ------------------------------------------------------------------------------------------------ sources and the catalog
def _src(s: Session, source_id: str) -> tuple[Source, SourceConfig]:
    src = s.get(Source, source_id)
    if not src:
        raise HTTPException(404, "source not found")
    cfg = SourceConfig.from_stored(src.config)
    if exportsvc.export_app(cfg) is None:
        raise HTTPException(409, "not a read-only export source")
    return src, cfg


@router.get("/sources/{source_id}")
def source_detail(source_id: str, s: DB, p: auth.Viewer) -> dict[str, Any]:
    src, cfg = _src(s, source_id)
    d = _source_summary(s, src, cfg)
    rows = s.scalars(select(ExportCatalog).where(ExportCatalog.source_id == source_id).order_by(ExportCatalog.export_id.desc()).limit(100)).all()
    d["catalog"] = [{"id": r.id, "export_id": r.export_id, "state": r.state, "completed_at": r.completed_at, "size_bytes": r.size_bytes, "artifacts": r.artifact_count, "snapshot_id": r.snapshot_id,
                     "imported_at": r.imported_at, "attempts": r.attempts, "error_code": r.error_code, "error": r.error, "job_id": r.job_id} for r in rows]  # fmt: skip
    jobs = s.scalars(select(Job).where(Job.source_id == source_id, Job.kind.in_(("backup", "export_discovery"))).order_by(Job.created_at.desc()).limit(20)).all()
    d["transfer_history"] = [{"id": j.id, "kind": j.kind, "state": j.state, "trigger": j.trigger, "created_at": j.created_at, "finished_at": j.finished_at, "bytes_done": j.bytes_done, "error": j.error} for j in jobs]
    snaps = s.scalars(select(Snapshot).where(Snapshot.source_id == source_id).order_by(Snapshot.created_at.desc()).limit(10)).all()
    d["snapshots"] = [{"id": x.id, "created_at": x.created_at, "size_bytes": x.logical_size, "consistency_class": x.consistency_class, "verification_class": x.verification_class, "status": x.status, "restore_test": (x.verification or {}).get("restore_test_status")} for x in snaps]
    st = s.get(ExportStatus, source_id)
    d["producer_report"] = next((h for h in ((st.health or {}).get("sources") or []) if isinstance(h, dict) and h.get("id") == d["export_source_id"]), None) if st else None
    d["producer_schedule"] = next((h for h in ((st.schedules or {}).get("sources") or []) if isinstance(h, dict) and h.get("id") == d["export_source_id"]), None) if st else None
    d["note"] = "'Import' downloads the next completed export. Backup Center never asks the production server to create a backup: it generates them on its own schedule."
    return d


@router.post("/sources/{source_id}/discover", response_model=JobOut, status_code=202)
def source_discover(source_id: str, request: Request, s: DB, p: auth.Operator) -> Job:
    src, cfg = _src(s, source_id)
    try:
        job = jobsvc.enqueue(s, src.id, kind="export_discovery", trigger="api", params={}, requested_by=p.name)
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"a job is already active ({e.job_id})") from e
    return job


@router.post("/sources/{source_id}/import", response_model=JobOut, status_code=202)
def source_import(source_id: str, request: Request, s: DB, p: auth.Operator) -> Job:
    """Imports the oldest completed export that is not imported yet. It never generates a backup on the production server."""
    src, cfg = _src(s, source_id)
    if not _app(cfg).export_source_id:
        raise HTTPException(409, "this is the server's connection source: create an import source for one of its exports")
    try:
        job = jobsvc.enqueue(s, src.id, kind="backup", trigger="manual", params={}, requested_by=p.name)
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"a job is already active ({e.job_id})") from e
    auth.audit(s, p.name, "export.import", source_id, {"job": job.id}, auth.client_ip(request))
    return job


@router.post("/catalog/{catalog_id}/retry", response_model=JobOut, status_code=202)
def retry_export(catalog_id: str, request: Request, s: DB, p: auth.Operator) -> Job:
    row = s.get(ExportCatalog, catalog_id)
    if not row:
        raise HTTPException(404, "export not found")
    if row.state == "rejected":
        raise HTTPException(409, "a rejected manifest is never trusted again; fix it on the production server (a new export is published with a new id)")
    if row.state not in ("failed", "expired"):
        raise HTTPException(409, f"the export is {row.state}: nothing to retry")
    if row.state == "expired":
        raise HTTPException(409, "the export no longer exists on the production server; it cannot be imported (production keeps generating new ones)")
    exportsvc.reset_for_retry(s, catalog_id)
    try:
        job = jobsvc.enqueue(s, row.source_id, kind="backup", trigger="manual", params={}, requested_by=p.name)
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"a job is already active ({e.job_id})") from e
    auth.audit(s, p.name, "export.retry", catalog_id, {"export_id": row.export_id}, auth.client_ip(request))
    return job


# ------------------------------------------------------------------------------------------------ migration from standard SSH
def migration_state(s: Session, server_id: str) -> dict[str, Any]:
    srv, hub, hcfg = _hub(s, server_id)
    st = s.get(ExportStatus, hub.id)
    mig = dict((st.migration if st else {}) or {})
    host = hcfg.ssh.host
    legacy: list[dict[str, Any]] = []
    for src in s.scalars(select(Source)).all():
        try:
            c = SourceConfig.from_stored(src.config)
        except ValueError:
            continue
        if c.ssh.host == host and c.ssh.mode == "ssh":
            legacy.append({"source_id": src.id, "name": src.name, "enabled": src.enabled and c.enabled, "schedule_enabled": bool(c.schedule.enabled and src.enabled), "health": src.health, "health_checked_at": src.health_checked_at})
    sources = _sources_of(s, server_id, host)
    imported = any(s.scalar(select(Snapshot.id).where(Snapshot.source_id == x.id).limit(1)) for x, _ in sources)
    verified = any((s.scalar(select(Snapshot.id).where(Snapshot.source_id == x.id, Snapshot.verification_class.in_(("RESTORE_VERIFIED", "STRUCTURE_VERIFIED"))).limit(1))) for x, _ in sources)
    steps = [
        {"key": "toolkit_installed", "label": "Local export toolkit installed and publishing its status", "done": bool(st and st.status_fetched_at), "verified_by": "published status document (reported by the server)"},
        {"key": "first_export_imported", "label": "A first export was generated locally and imported", "done": imported, "verified_by": "Backup Center catalog"},
        {"key": "import_verified", "label": "The imported backup passed verification", "done": verified, "verified_by": "Backup Center verification"},
        {"key": "recovery_validated", "label": "Recovery readiness validated (a restore rehearsal)", "done": bool(mig.get("recovery_validated")), "verified_by": "administrator statement"},
        {"key": "admin_approved", "label": "An administrator approved the migration", "done": bool(mig.get("admin_approved")), "verified_by": "administrator statement"},
        {"key": "legacy_schedules_disabled", "label": "The old central schedules for this host are disabled", "done": bool(legacy) is False or all(not x["schedule_enabled"] for x in legacy), "verified_by": "Backup Center configuration"},
        {"key": "legacy_credentials_revoked", "label": "The old unrestricted SSH access was revoked ON THE PRODUCTION SERVER", "done": bool(mig.get("legacy_credentials_revoked")), "verified_by": "administrator statement (Backup Center cannot revoke it and does not claim to)"},
    ]
    return {"steps": steps, "legacy_sources": legacy, "security_complete": all(x["done"] for x in steps),
            "note": "The migration is not security-complete while the old unrestricted SSH credentials remain valid. Revoke them on the production server (remove the key from authorized_keys), then confirm here."}


@router.get("/servers/{server_id}/migration")
def get_migration(server_id: str, s: DB, p: auth.Viewer) -> dict[str, Any]:
    return migration_state(s, server_id)


@router.put("/servers/{server_id}/migration")
def set_migration(server_id: str, body: MigrationIn, request: Request, s: DB, p: auth.Admin) -> dict[str, Any]:
    srv, hub, hcfg = _hub(s, server_id)
    row = exportsvc.status_row(s, hub.id)
    mig = dict(row.migration or {})
    for k, v in body.model_dump(exclude_none=True).items():
        mig[k] = bool(v)
        mig[f"{k}_by"], mig[f"{k}_at"] = p.name, exportsvc.utcnow().isoformat()
    row.migration = mig
    auth.audit(s, p.name, "export.migration", server_id, body.model_dump(exclude_none=True), auth.client_ip(request))
    s.flush()
    return migration_state(s, server_id)


# ------------------------------------------------------------------------------------------------ disabling the old way, retiring and deleting
class LegacyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    disabled: bool = True


@router.post("/servers/{server_id}/legacy/{source_id}/disable")
def disable_legacy(server_id: str, source_id: str, body: LegacyIn, request: Request, s: DB, p: auth.Admin) -> dict[str, Any]:
    """Disables (or re-enables) a standard-SSH source of the SAME host: its schedule stops and it can no longer be run. History, snapshots and offsite copies are kept.
    This does not revoke anything on the production server: remove the old key there yourself."""
    srv, hub, hcfg = _hub(s, server_id)
    src = s.get(Source, source_id)
    if not src:
        raise HTTPException(404, "source not found")
    cfg = SourceConfig.from_stored(src.config)
    if cfg.ssh.mode != "ssh" or cfg.ssh.host != hcfg.ssh.host:
        raise HTTPException(409, "this is not a standard-SSH source of the same host")
    if body.disabled and s.scalars(select(Job).where(Job.source_id == source_id, Job.state.in_(ACTIVE_STATES))).first() is not None:
        raise HTTPException(409, "a job of this source is running: wait for it to finish or open the active job, then disable it")
    cfg.enabled = not body.disabled
    upsert_source(s, cfg, p.name)
    auth.audit(s, p.name, "export.legacy.disable" if body.disabled else "export.legacy.enable", source_id, {"server": server_id}, auth.client_ip(request))
    return {"source_id": source_id, "enabled": cfg.enabled, "note": "The old SSH access still works on the production server until you revoke it there."}


def _import_sources(s: Session, server_id: str, hub: Source, hcfg: SourceConfig) -> list[Source]:
    return [x for x, _ in _sources_of(s, server_id, hcfg.ssh.host)] if hub else []


@router.post("/servers/{server_id}/retire")
def retire_server(server_id: str, request: Request, s: DB, p: auth.Admin) -> dict[str, Any]:
    """Stops using this server without losing anything: its connection source and import sources are disabled; every imported backup, the catalog and the history stay."""
    srv, hub, hcfg = _hub(s, server_id)
    mine = _import_sources(s, server_id, hub, hcfg)
    if s.scalars(select(Job).where(Job.source_id.in_([hub.id, *[x.id for x in mine]]), Job.state.in_(ACTIVE_STATES))).first() is not None:
        raise HTTPException(409, "a job is running: wait for it to finish or open the active job")
    for x in (hub, *mine):
        c = SourceConfig.from_stored(x.config)
        c.enabled = False
        upsert_source(s, c, p.name)
    auth.audit(s, p.name, "export.server.retire", server_id, {"sources": [x.id for x in mine]}, auth.client_ip(request))
    return {"retired": True, "disabled_sources": [hub.id, *[x.id for x in mine]], "note": "Remove the key on the production server too: sudo rm /etc/ssh/authorized_keys/backup-export (or ./uninstall.sh)."}


@router.delete("/servers/{server_id}")
def delete_server(server_id: str, request: Request, s: DB, p: auth.Admin) -> dict[str, Any]:
    """Deletes the registration: connection source, import sources, catalog, stored key. Refused while a job runs, while a source belongs to a backup group,
    and when imported backups exist (those are real recovery points: use *retire*, which keeps them). Nothing is ever changed on the production server."""
    srv, hub, hcfg = _hub(s, server_id)
    mine = _import_sources(s, server_id, hub, hcfg)
    ids = [hub.id, *[x.id for x in mine]]
    if s.scalars(select(Job).where(Job.source_id.in_(ids), Job.state.in_(ACTIVE_STATES))).first() is not None:
        raise HTTPException(409, "a job is running: wait for it to finish or open the active job, then delete")
    if s.scalar(select(BackupGroupComponent.id).where(BackupGroupComponent.source_id.in_(ids))):
        raise HTTPException(409, "a source of this server is a component of a backup group: remove it from the group first")
    kept = {i: n for i in ids if (n := s.scalar(select(func.count()).select_from(Snapshot).where(Snapshot.source_id == i)))}
    if kept:
        raise HTTPException(409, f"imported backups exist ({sum(kept.values())} snapshot(s) in {', '.join(kept)}) and they are kept: use Retire to stop using this server without losing them")
    job_ids = list(s.scalars(select(Job.id).where(Job.source_id.in_(ids))))
    if job_ids:
        for model in (JobEvent, JobTransition, JobResource, ApplicationExecution):
            s.execute(delete(model).where(model.job_id.in_(job_ids)))
        s.execute(delete(Job).where(Job.id.in_(job_ids)))
    s.execute(delete(ExportCatalog).where(ExportCatalog.source_id.in_(ids)))
    s.execute(delete(ExportStatus).where(ExportStatus.source_id.in_(ids)))
    for sid in ids:
        delete_source_row(s, sid)
    s.delete(srv)
    st = get_settings()
    for sid in ids:
        shutil.rmtree(st.data_dir / "secrets" / sid, ignore_errors=True)  # the stored private key goes with it
    auth.audit(s, p.name, "export.server.delete", server_id, {"sources": ids}, auth.client_ip(request))
    return {"deleted": True, "sources": ids, "note": "Nothing was changed on the production server: remove the key there too (sudo rm /etc/ssh/authorized_keys/backup-export, or ./uninstall.sh)."}

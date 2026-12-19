"""Dashboard, integrity, recovery, storage, schedules, notifications, audit, settings, health."""

from __future__ import annotations

import shutil
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from ...core.config import ScheduleConfig, SourceConfig, get_settings
from ...core.db import get_session
from ...core.logging import redact
from ...models import (
    ACTIVE_STATES,
    AlertState,
    AuditLog,
    Heartbeat,
    Job,
    JobResource,
    RecoveryRequest,
    Setting,
    Snapshot,
    SnapshotFile,  # fmt: skip
    Source,
    StorageRepository,
    Verification,
)
from ...models.base import utcnow
from ...monitoring import metrics, notify
from ...schemas.api import JobOut, RecoveryIn, RepoCheckIn, RetentionApplyIn, SettingsPatch
from ...security import auth
from ...services import jobs as jobsvc
from ...services import retention as retsvc
from ...services import setup_check
from ...services import sources as srcsvc
from ...storage.layout import MARKER, StorageError, check_storage, dir_size
from ..deps import paginate

router = APIRouter()
DB = Annotated[Session, Depends(get_session)]


# ------------------------------------------------------------------------------------------------- health
@router.get("/health", tags=["health"])
def health() -> dict:
    return {"status": "ok", "time": utcnow().isoformat()}


@router.get("/readiness", tags=["health"])
def readiness(response: Response, s: DB) -> dict:
    st = get_settings()
    checks: dict[str, bool] = {}
    try:
        s.execute(select(1))
        checks["database"] = True
    except Exception:  # noqa: BLE001
        checks["database"] = False
    try:
        check_storage(st, writer=False, check_space=False)
        checks["storage"] = True
    except StorageError:
        checks["storage"] = False
    ok = all(checks.values())
    if not ok:
        response.status_code = 503
    return {"ready": ok, "checks": checks}


def _hb_age(s: Session, comp: str) -> float | None:
    rows = s.scalars(select(Heartbeat).where(Heartbeat.component.like(f"{comp}%"))).all()
    return min(((utcnow() - r.at).total_seconds() for r in rows), default=None)


# --------------------------------------------------------------------------------------------- dashboard
@router.get("/dashboard", tags=["dashboard"])
def dashboard(s: DB, p: auth.Viewer) -> dict:
    st = get_settings()
    now = utcnow()
    sources = s.scalars(select(Source).where(Source.enabled.is_(True))).all()
    out_sources = []
    for src in sources:
        cfg = SourceConfig.from_stored(src.config)
        last = s.scalars(select(Snapshot).where(Snapshot.source_id == src.id, Snapshot.status != "expired").order_by(Snapshot.created_at.desc())).first()
        age = (now - last.created_at).total_seconds() if last else None
        rpo = cfg.rpo_hours(st.freshness_hours)
        fresh = age is not None and age < rpo * 3600
        v = last.verification if last else {}
        recoverable = v.get("restore_test_status")
        last_failure = s.scalars(select(Job).where(Job.source_id == src.id, Job.kind == "backup", Job.state.in_(("FAILED", "QUARANTINED"))).order_by(Job.created_at.desc())).first()
        latest_job = s.scalars(select(Job).where(Job.source_id == src.id, Job.kind == "backup").order_by(Job.created_at.desc())).first()
        failing = bool(latest_job and latest_job.state in ("FAILED", "QUARANTINED", "RETRYING"))
        setup = setup_check.source_setup(s, src)
        drills = s.scalars(select(Verification).where(Verification.source_id == src.id, Verification.kind == "recovery_drill").order_by(Verification.started_at.desc()).limit(1)).all()
        drill = drills[0] if drills else None
        drill_failed = bool(drill and drill.status == "failed")
        rt = s.scalars(select(Verification).where(Verification.source_id == src.id, Verification.kind == "restore_test", Verification.status == "passed").order_by(Verification.started_at.desc()).limit(1)).first()
        observed_rto = None
        if rt and rt.details:
            durs = [r.get("duration_s") or r.get("restore_duration_s") for r in rt.details.get("results", [])]
            observed_rto = round(sum(d for d in durs if d), 1) if any(durs) else None
        if observed_rto is None and cfg.application is not None:  # application sources: the isolated restore verification is the RTO measurement
            arv = s.scalars(select(Verification).where(Verification.source_id == src.id, Verification.kind == "app_restore_test", Verification.status == "passed").order_by(Verification.started_at.desc()).limit(1)).first()
            if arv and (arv.details or {}).get("duration_s"):
                observed_rto = float(arv.details["duration_s"])
        rto_target = cfg.objectives.rto_minutes
        if last is None:
            protection = "unprotected"
        elif not fresh or failing or drill_failed:
            protection = "at_risk"
        elif recoverable != "passed":
            protection = "unproven"  # fresh but not proven recoverable: never shown as green
        elif st.require_setup_for_protected and any(i["code"] in setup_check.BLOCKING_CODES for i in setup["issues"]):
            protection = "unproven"  # opt-in: coverage not reviewed / preview errors / offsite never tested
        else:
            protection = "protected"
        out_sources.append({
            "id": src.id, "name": src.name, "read_only_export": cfg.ssh.mode != "ssh", "protection": protection, "last_verified_at": last.created_at if last else None,
            "last_verified_age_seconds": age, "last_snapshot_id": last.id if last else None, "restore_test_status": recoverable or "not_tested",
            "next_run_at": src.next_run_at if cfg.schedule.enabled else None, "health": src.health, "failing": failing,
            "last_failure": {"job_id": last_failure.id, "at": last_failure.finished_at, "error": last_failure.error} if last_failure else None,
            "resources": {"databases": len(cfg.enabled_databases()), "directories": len(cfg.directories)},
            "objectives": {
                "rpo_hours": rpo, "rpo_met": fresh, "rto_minutes": rto_target, "observed_rto_seconds": observed_rto,
                "rto_met": None if rto_target is None or observed_rto is None else observed_rto <= rto_target * 60,
            },
            "setup_issues": [i["code"] for i in setup["issues"]],
            "last_snapshot": {"file_count": last.file_count, "logical_size": last.logical_size, "storage_mode": last.storage_mode} if last else None,
            "last_drill": {"status": drill.status, "at": drill.finished_at or drill.started_at, "duration_seconds": (drill.details or {}).get("duration_s")} if drill else None,
        })  # fmt: skip
    active = s.scalars(select(Job).where(Job.state.in_(ACTIVE_STATES), Job.kind != "connection_test")).all()
    recent_fail = s.scalars(select(Job).where(Job.state.in_(("FAILED", "QUARANTINED")), Job.created_at > now - timedelta(days=7)).order_by(Job.created_at.desc()).limit(10)).all()
    try:
        u = shutil.disk_usage(st.verified_dir)
        storage: dict[str, Any] = {"total": u.total, "free": u.free, "used": u.used, "ok": u.free > max(st.min_free_bytes, u.total * st.min_free_percent / 100)}
    except OSError:
        storage = {"total": None, "free": None, "used": None, "ok": False}
    cal = s.execute(select(func.date(Job.created_at), Job.state, func.count()).where(Job.kind == "backup", Job.created_at > now - timedelta(days=120)).group_by(func.date(Job.created_at), Job.state)).all()
    calendar: dict[str, dict[str, int]] = {}
    for d, state, n in cal:
        calendar.setdefault(str(d), {})[state] = n
    alerts = [{"key": a.dedup_key, "title": a.title, "severity": a.severity, "since": a.first_seen_at or a.last_sent_at} for a in s.scalars(select(AlertState).where(AlertState.active.is_(True)))]
    hb = {"worker_age_seconds": _hb_age(s, "worker"), "scheduler_age_seconds": _hb_age(s, "scheduler")}
    if hb["worker_age_seconds"] is None or hb["worker_age_seconds"] > 120:
        alerts.append({"key": "worker", "title": "No recent worker heartbeat", "severity": "error", "since": None})
    if hb["scheduler_age_seconds"] is None or hb["scheduler_age_seconds"] > 120:
        alerts.append({"key": "scheduler", "title": "No recent scheduler heartbeat", "severity": "error", "since": None})
    return {
        "sources": out_sources, "active_jobs": [JobOut.model_validate(j) for j in active], "recent_failures": [JobOut.model_validate(j) for j in recent_fail],
        "storage": storage, "storage_mode": st.storage_mode, "host_backup_root": st.host_backup_root, "calendar": calendar, "alerts": alerts, "heartbeats": hb,
    }  # fmt: skip


# ------------------------------------------------------------------------------------------- integrity
@router.get("/integrity", tags=["integrity"])
def integrity(s: DB, p: auth.Viewer, source_id: str | None = None) -> dict:
    """Resource-level verification matrix for the newest verified job of each source + repository checks."""
    out = []
    for src in s.scalars(select(Source)):
        if source_id and src.id != source_id:
            continue
        job = s.scalars(select(Job).where(Job.source_id == src.id, Job.kind == "backup", Job.snapshot_id.is_not(None)).order_by(Job.created_at.desc())).first()
        rows = []
        if job:
            for r in s.scalars(select(JobResource).where(JobResource.job_id == job.id).order_by(JobResource.kind, JobResource.name)):
                rows.append({"kind": r.kind, "name": r.name, "required": r.required, "transfer": r.transfer, "sha256": r.sha256, "archive": r.archive, "restore": r.restore,
                             "application": r.application, "details": r.details})  # fmt: skip
        checks = s.scalars(select(Verification).where(Verification.source_id == src.id).order_by(Verification.started_at.desc()).limit(20)).all()
        out.append({
            "source_id": src.id, "source_name": src.name, "job_id": job.id if job else None, "snapshot_id": job.snapshot_id if job else None,
            "checked_at": job.finished_at if job else None, "matrix": rows,
            "verifications": [{"id": v.id, "kind": v.kind, "level": v.level, "status": v.status, "snapshot_id": v.snapshot_id, "started_at": v.started_at, "finished_at": v.finished_at, "details": v.details} for v in checks],
        })  # fmt: skip
    return {"sources": out, "legend": ["passed", "failed", "pending", "not_tested", "not_applicable", "warning"]}


@router.post("/integrity/repository-check", response_model=JobOut, status_code=202, tags=["integrity"])
def repo_check(body: RepoCheckIn, request: Request, s: DB, p: auth.Operator) -> Job:
    try:
        job = jobsvc.enqueue(s, body.source_id, kind="repository_check", trigger="api", params={"level": body.level, "subset": "10%"}, requested_by=p.name)
    except LookupError as e:
        raise HTTPException(404, "source not found") from e
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"a job is already active for this source ({e.job_id})") from e
    auth.audit(s, p.name, "repository.check", body.source_id, {"level": body.level}, auth.client_ip(request))
    return job


# --------------------------------------------------------------------------------------------- recovery
@router.get("/recovery", tags=["recovery"])
def list_recovery(s: DB, p: auth.Viewer, page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200)) -> dict:
    rows, total = paginate(s, select(RecoveryRequest).order_by(RecoveryRequest.created_at.desc()), page, page_size)
    return {"items": [_rec(r) for r in rows], "total": total, "page": page, "page_size": page_size}


def _rec(r: RecoveryRequest) -> dict:
    return {"id": r.id, "snapshot_id": r.snapshot_id, "source_id": r.source_id, "resources": r.resources, "mode": r.mode, "destination": r.destination,
            "status": r.status, "requested_by": r.requested_by, "created_at": r.created_at, "finished_at": r.finished_at, "job_id": r.job_id, "report": r.report}  # fmt: skip


@router.get("/recovery/{rid}", tags=["recovery"])
def get_recovery(rid: str, s: DB, p: auth.Viewer) -> dict:
    r = s.get(RecoveryRequest, rid)
    if not r:
        raise HTTPException(404, "recovery request not found")
    return _rec(r)


@router.post("/recovery/validate", tags=["recovery"])
def validate_recovery(body: RecoveryIn, s: DB, p: auth.Operator) -> dict:
    st = get_settings()
    snap = s.get(Snapshot, body.snapshot_id)
    if not snap or snap.status == "expired":
        raise HTTPException(404, "snapshot not found")
    wanted = [w.rstrip("/") for w in body.resources]
    cond = SnapshotFile.snapshot_id == snap.id
    if wanted:
        cond = and_(cond, or_(*[or_(SnapshotFile.path == w, SnapshotFile.path.startswith(w + "/", autoescape=True)) for w in wanted]))
    n_files, total = s.execute(select(func.count(), func.coalesce(func.sum(SnapshotFile.size_bytes), 0)).where(cond)).one()
    free = shutil.disk_usage(st.recovery_dir).free
    issues = []
    if not n_files:
        issues.append("no files match the selection")
    if body.mode == "production_restore":
        issues.append("direct production restore is disabled" if not st.allow_production_restore else "direct production restore is not implemented in this version; use the exported files with the documented procedure")
    if body.mode == "export" and p.role != "admin":
        issues.append("exports require the admin role")
    if (total or 0) * 1.1 > free:
        issues.append("insufficient free space in the recovery directory")
    return {"ok": not issues, "issues": issues, "files": n_files, "bytes": int(total or 0), "free_bytes": free, "destination": f"{st.host_backup_root}/recovery/ (one sub-directory per request)"}


@router.post("/recovery", response_model=JobOut, status_code=202, tags=["recovery"])
def start_recovery(body: RecoveryIn, request: Request, s: DB, p: auth.Operator) -> Job:
    snap = s.get(Snapshot, body.snapshot_id)
    if not snap or snap.status == "expired":
        raise HTTPException(404, "snapshot not found")
    for r in body.resources:
        if ".." in r.split("/") or r.startswith("/") or "\x00" in r:
            raise HTTPException(422, f"invalid resource path {r!r}")
    st = get_settings()
    if body.mode == "production_restore":
        if not st.allow_production_restore:
            raise HTTPException(403, "direct production restore is disabled by configuration (BC_ALLOW_PRODUCTION_RESTORE)")
        raise HTTPException(501, "direct production restore is intentionally not implemented; restore from an export using the runbook")
    if body.mode == "export" and p.role != "admin":
        raise HTTPException(403, "exports require the admin role")
    if body.mode == "export" and not body.acknowledge_sensitive:
        from ...services.application import export_needs_ack
        from .snapshots import _sensitive_paths

        if export_needs_ack(_sensitive_paths(snap), body.resources):
            raise HTTPException(409, "this export includes secret-bearing files (configuration / credentials): repeat with acknowledge_sensitive=true to confirm; the export is audited")
    req = RecoveryRequest(snapshot_id=snap.id, source_id=snap.source_id, resources=body.resources, mode=body.mode, requested_by=p.name)
    s.add(req)
    s.flush()
    kind = "export" if body.mode == "export" else "restore_test"
    try:
        job = jobsvc.enqueue(s, snap.source_id, kind=kind, trigger="api", params={"snapshot_id": snap.id, "resources": body.resources, "request_id": req.id}, requested_by=p.name)
    except jobsvc.ActiveJobExists as e:
        raise HTTPException(409, f"a job is already active for this source ({e.job_id})") from e
    req.job_id, req.status = job.id, "running"
    auth.audit(s, p.name, f"recovery.{body.mode}", snap.id, {"resources": body.resources, "request": req.id}, auth.client_ip(request))
    return job


# ----------------------------------------------------------------------------------------------- storage
def _usage(path: Path) -> int | None:
    try:
        return dir_size(path).physical if path.exists() else 0
    except OSError:
        return None


@router.get("/storage", tags=["storage"])
def storage(s: DB, p: auth.Viewer) -> dict:
    st = get_settings()
    info: dict[str, Any] = {"mode": st.storage_mode, "host_backup_root": st.host_backup_root, "container_paths": {"verified": str(st.verified_dir), "repositories": str(st.repositories_dir), "staging": str(st.staging_dir), "quarantine": str(st.quarantine_dir)},
                            "mount_ok": True, "mount_error": None}  # fmt: skip
    try:
        check_storage(st, writer=False, check_space=False)
    except StorageError as e:
        info.update(mount_ok=False, mount_error=str(e))
    try:
        u = shutil.disk_usage(st.verified_dir)
        info["filesystem"] = {"total": u.total, "free": u.free, "used": u.used}
    except OSError:
        info["filesystem"] = None
    logical = s.scalar(select(func.coalesce(func.sum(Snapshot.logical_size), 0)).where(Snapshot.status != "expired")) or 0
    repo_bytes = _usage(st.repositories_dir)
    verified_bytes = _usage(st.verified_dir)
    info.update(logical_backup_bytes=int(logical), repository_bytes=repo_bytes, verified_dir_bytes=verified_bytes, quarantine_bytes=_usage(st.quarantine_dir), staging_bytes=_usage(st.staging_dir), recovery_bytes=_usage(st.recovery_dir))
    physical = repo_bytes if st.storage_mode == "restic" else verified_bytes
    info["deduplication"] = {"ratio": round(logical / physical, 2) if physical else None, "logical_bytes": int(logical), "physical_bytes": physical,
                             "note": "ratio of logical backup size to bytes physically stored"}  # fmt: skip
    growth = s.execute(select(func.date(Snapshot.created_at), func.sum(Snapshot.logical_size)).where(Snapshot.status != "expired").group_by(func.date(Snapshot.created_at)).order_by(func.date(Snapshot.created_at))).all()
    info["growth"] = [{"date": str(d), "logical_bytes": int(v or 0)} for d, v in growth]
    info["retention"] = {src.id: SourceConfig.from_stored(src.config).retention.model_dump() for src in s.scalars(select(Source))}
    maint = {}
    for src in s.scalars(select(Source)):
        last = s.scalars(select(Verification).where(Verification.source_id == src.id, Verification.kind == "repository_check").order_by(Verification.started_at.desc())).first()
        maint[src.id] = {"last_check": last.started_at if last else None, "last_check_level": last.level if last else None, "last_check_status": last.status if last else None}
    info["maintenance"] = maint
    info["alerts"] = []
    if info["filesystem"] and info["filesystem"]["free"] < max(st.min_free_bytes, info["filesystem"]["total"] * st.min_free_percent / 100):
        info["alerts"].append("free space below threshold")
    if not info["mount_ok"]:
        info["alerts"].append("storage mount unavailable or uninitialised")
    info["marker"] = MARKER
    return info


@router.get("/sources/{source_id}/objectives/history", tags=["dashboard"])
def objectives_history(source_id: str, s: DB, p: auth.Viewer, days: int = Query(30, ge=1, le=365)) -> dict:
    """Observed RPO per day (the oldest the newest backup got) and restore durations over time, against the targets."""
    from datetime import timedelta

    from ...services import objectives as objsvc

    src = s.get(Source, source_id)
    if not src:
        raise HTTPException(404, "source not found")
    st = get_settings()
    cfg = SourceConfig.from_stored(src.config)
    now = utcnow()
    since = now - timedelta(days=days)
    times = [t for (t,) in s.execute(select(Snapshot.created_at).where(Snapshot.source_id == source_id, Snapshot.created_at > since - timedelta(days=60)))]
    rpo = cfg.rpo_hours(st.freshness_hours)
    rows = objsvc.daily_worst_age(times, since, now, st.timezone)
    for r in rows:
        r["met"] = None if r["worst_age_hours"] is None else r["worst_age_hours"] <= rpo
    rto = cfg.objectives.rto_minutes
    restores = []
    for v in s.scalars(select(Verification).where(Verification.source_id == source_id, Verification.kind.in_(("restore_test", "recovery_drill")), Verification.started_at > since).order_by(Verification.started_at)):
        if v.kind == "restore_test":
            durs = [r.get("duration_s") or r.get("restore_duration_s") for r in (v.details or {}).get("results", [])]
            dur = round(sum(d for d in durs if d), 1) if any(durs) else None
        else:
            dur = (v.details or {}).get("duration_s")
        restores.append({"at": v.finished_at or v.started_at, "kind": v.kind, "status": v.status, "duration_seconds": dur,
                         "met": None if rto is None or dur is None or v.status != "passed" else dur <= rto * 60})
    return {"source_id": source_id, "days": days, "rpo_hours": rpo, "rto_minutes": rto, "daily": rows, "restores": restores}


@router.get("/storage/health", tags=["storage"])
def storage_health_view(s: DB, p: auth.Viewer) -> dict:
    """One view of every storage location: mount identity, capacity and single-failure-domain warnings."""
    from ...services import setup_check

    has_offsite = bool(s.scalar(select(func.count()).select_from(StorageRepository).where(StorageRepository.enabled.is_(True))))
    return setup_check.storage_health(get_settings(), has_offsite)


@router.get("/storage/retention/preview", tags=["storage"])
def retention_preview(s: DB, p: auth.Viewer, source_id: str) -> dict:
    try:
        return retsvc.preview(get_settings(), source_id)
    except LookupError as e:
        raise HTTPException(404, "source not found") from e


@router.post("/storage/retention/apply", tags=["storage"], status_code=202)
def retention_apply(body: RetentionApplyIn, request: Request, s: DB, p: auth.Admin) -> dict:
    if not body.confirm:
        raise HTTPException(422, "set confirm=true after reviewing the preview")
    ids = [body.source_id] if body.source_id else [x.id for x in s.scalars(select(Source))]
    jobs, skipped = [], []
    for sid in ids:
        try:
            jobs.append(jobsvc.enqueue(s, sid, kind="retention", trigger="api", params={"prune": body.prune}, requested_by=p.name).id)
        except jobsvc.ActiveJobExists:
            skipped.append(sid)
        except LookupError as e:
            raise HTTPException(404, "source not found") from e
    auth.audit(s, p.name, "retention.apply", body.source_id, {"jobs": jobs, "skipped": skipped}, auth.client_ip(request))
    return {"jobs": jobs, "skipped_busy": skipped}


# ----------------------------------------------------------------------------------------------- schedules
@router.get("/schedules", tags=["schedules"])
def schedules(s: DB, p: auth.Viewer) -> list[dict]:
    out = []
    for src in s.scalars(select(Source)):
        cfg = SourceConfig.from_stored(src.config)
        out.append({"source_id": src.id, "name": src.name, "enabled": src.enabled and cfg.schedule.enabled, "schedule": cfg.schedule.model_dump(), "next_run_at": src.next_run_at, "last_scheduled_at": src.last_scheduled_at})
    return out


@router.put("/schedules/{source_id}", tags=["schedules"])
def put_schedule(source_id: str, body: ScheduleConfig, request: Request, s: DB, p: auth.Admin) -> dict:
    src = s.get(Source, source_id)
    if not src:
        raise HTTPException(404, "source not found")
    cfg = SourceConfig.from_stored({**src.config, "schedule": body.model_dump()})
    srcsvc.upsert_source(s, cfg, p.name)
    auth.audit(s, p.name, "schedule.update", source_id, body.model_dump(), auth.client_ip(request))
    return {"source_id": source_id, "schedule": body.model_dump(), "next_run_at": src.next_run_at}


# ------------------------------------------------------------------------------------------ notifications
@router.get("/notifications", tags=["notifications"])
def get_notifications(s: DB, p: auth.Admin) -> dict:
    pol = notify.load_policy()
    pol["events_catalog"] = notify.EVENTS
    alerts = [{"key": a.dedup_key, "title": a.title, "severity": a.severity, "last_sent_at": a.notified_at, "last_seen_at": a.last_sent_at, "first_seen_at": a.first_seen_at, "count": a.count, "active": a.active} for a in s.scalars(select(AlertState).order_by(AlertState.last_sent_at.desc()).limit(50))]
    return {"policy": pol, "alerts": alerts}


@router.put("/notifications", tags=["notifications"])
def put_notifications(body: dict, request: Request, s: DB, p: auth.Admin) -> dict:
    st = get_settings()
    cur: dict[str, Any] = notify.load_policy()
    secrets_in = body.pop("secrets", {}) or {}
    pol: dict[str, Any] = {"events": {**cur["events"], **body.get("events", {})}, "dedup_window_minutes": int(body.get("dedup_window_minutes", cur["dedup_window_minutes"])),
           "providers": {k: {**cur["providers"][k], **body.get("providers", {}).get(k, {})} for k in cur["providers"]}}  # fmt: skip
    qh = {**cur["quiet_hours"], **(body.get("quiet_hours") or {})}
    try:
        from datetime import time as _t
        from zoneinfo import ZoneInfo

        _t.fromisoformat(qh["start"]), _t.fromisoformat(qh["end"])
        if qh.get("timezone"):
            ZoneInfo(qh["timezone"])
    except Exception as e:  # noqa: BLE001
        raise HTTPException(422, "quiet_hours needs HH:MM start/end and a valid IANA timezone") from e
    esc = int(body.get("escalate_after_minutes", cur["escalate_after_minutes"]))
    if not 0 <= esc <= 10080:
        raise HTTPException(422, "escalate_after_minutes must be between 0 and 10080")
    pol["quiet_hours"], pol["escalate_after_minutes"] = {**qh, "enabled": bool(qh.get("enabled"))}, esc
    d = st.data_dir / "secrets" / "_notify"
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o700)
    mapping = {"email_password": ("email", "password_file"), "telegram_bot_token": ("telegram", "bot_token_file"), "webhook_secret": ("webhook", "secret_file")}
    for k, (prov, field) in mapping.items():
        if secrets_in.get(k):
            srcsvc.write_secret(d / k, secrets_in[k])
            pol["providers"][prov][field] = str(d / k)
    row = s.get(Setting, "notifications")
    if row:
        row.value = pol
    else:
        s.add(Setting(key="notifications", value=pol))
    auth.audit(s, p.name, "notifications.update", None, {"events": pol["events"], "providers_enabled": [k for k, v in pol["providers"].items() if v.get("enabled")]}, auth.client_ip(request))
    return {"ok": True}


_NEXT_CHECK = {
    "missing_backup": "Open the latest backup job of this source and read its failed stage; run Test connection on the source.",
    "repeated_warnings": "Open the last backups' warnings: they repeat, so fix the cause (unstable files, hooks, preflight) instead of ignoring them.",
    "shrinking_backup": "Compare the newest snapshot with the previous one (Compare tab) and check the source path, mounts and excludes. Retention is paused for flagged snapshots.",
    "repository_check_failed": "Run a full repository check and review the Integrity page; do not prune until it passes.",
    "recovery_drill_failed": "Open the failed offsite recovery job; verify the offsite key, bucket access and object versions.",
    "offsite_stale": "Open Repositories: check failed replication jobs, credentials and the repository connection test.",
    "metadata_backup_stale": "Run `backup-center admin metadata-status`; check the encryption key and that the backup directory is writable.",
    "low_storage": "Free space or enlarge the disk; review the retention preview before applying it.",
    "source_unreachable": "Run Test connection on the source; check SSH keys, host key and firewall.",
}


@router.get("/incidents", tags=["notifications"])
def incidents(s: DB, p: auth.Viewer) -> list[dict]:
    """Active alerts with the context an operator needs: failed stage, last good snapshot, next check, acknowledgement."""
    out = []
    acks = notify._extra(s)["acks"]  # same session: a second one would wait for this one's write lock
    for a in s.scalars(select(AlertState).where(AlertState.active.is_(True)).order_by(AlertState.first_seen_at)):
        event, _, sid = a.dedup_key.partition(":")
        src = s.get(Source, sid) if sid and sid != "-" else None
        item: dict[str, Any] = {"key": a.dedup_key, "event": event, "title": a.title, "severity": a.severity, "since": a.first_seen_at or a.last_sent_at,
                                "count": a.count, "source_id": src.id if src else None, "source_name": src.name if src else None,
                                "next_check": _NEXT_CHECK.get(event, "Open the related job or page and read the error; re-run the failed step."), "acknowledged": acks.get(a.dedup_key)}
        if src:
            failed = s.scalars(select(Job).where(Job.source_id == src.id, Job.state.in_(("FAILED", "QUARANTINED")), Job.kind != "connection_test").order_by(Job.created_at.desc())).first()
            good = s.scalars(select(Snapshot).where(Snapshot.source_id == src.id, Snapshot.status != "expired").order_by(Snapshot.created_at.desc())).first()
            item["failed_job"] = {"id": failed.id, "kind": failed.kind, "state": failed.state, "stage": next(reversed(failed.stage_durations), None) if failed.stage_durations else None, "error_code": (failed.error or {}).get("code"),
                                  "message": redact(str((failed.error or {}).get("message", "")))[:300], "at": failed.finished_at} if failed else None
            item["last_good_snapshot"] = {"id": good.id, "created_at": good.created_at} if good else None
        out.append(item)
    return out


@router.post("/alerts/ack", tags=["notifications"])
def ack_alert(body: dict, request: Request, s: DB, p: auth.Operator) -> dict:
    key = str(body.get("key", ""))
    if not notify.acknowledge(key, p.name):
        raise HTTPException(404, "no active alert with this key")
    auth.audit(s, p.name, "alert.acknowledge", key, ip=auth.client_ip(request))
    return {"ok": True}


@router.post("/notifications/test", tags=["notifications"])
def test_notification(p: auth.Admin) -> dict:
    sent = notify.notify("backup_failed", "Test notification", "This is a test message from Backup Center.", dedup_key=f"test:{utcnow().timestamp()}", force=True)
    return {"dispatched": sent}


# --------------------------------------------------------------------------------------------------- audit
@router.get("/audit", tags=["audit"])
def audit_log(s: DB, p: auth.Admin, action: str | None = None, actor: str | None = None, page: int = Query(1, ge=1), page_size: int = Query(100, ge=1, le=500)) -> dict:
    q = select(AuditLog).order_by(AuditLog.id.desc())
    if action:
        q = q.where(AuditLog.action.startswith(action))
    if actor:
        q = q.where(AuditLog.actor == actor)
    rows, total = paginate(s, q, page, page_size)
    return {"items": [{"id": r.id, "ts": r.ts, "actor": r.actor, "action": r.action, "target": r.target, "ip": r.ip, "detail": r.detail, "correlation_id": r.correlation_id} for r in rows], "total": total, "page": page, "page_size": page_size}


# ------------------------------------------------------------------------------------------------ settings
@router.get("/settings", tags=["settings"])
def get_app_settings(s: DB, p: auth.Viewer) -> dict:
    st = get_settings()
    row = s.get(Setting, "defaults")
    return {
        "application": {"timezone": st.timezone, "default_schedule": st.backup_schedule, "demo_mode": st.demo_mode},
        "defaults": row.value if row else {"retention": {"daily": st.retention_daily, "weekly": st.retention_weekly, "monthly": st.retention_monthly, "yearly": st.retention_yearly}, "verification": {"database_restore_test": st.restore_test_enabled}},
        "runtime": {"max_parallel_jobs": st.max_parallel_jobs, "retry_attempts": st.retry_attempts, "restore_test_enabled": st.restore_test_enabled, "freshness_hours": st.freshness_hours},
        "infrastructure": [  # changing these requires editing .env / docker-compose.yml and restarting the containers
            {"key": "BACKUP_ROOT", "value": st.host_backup_root, "requires_restart": True, "note": "Host bind-mount path. Edit .env, run init-storage.sh for the new location, then `docker compose up -d`. This UI cannot remount host filesystems."},
            {"key": "BC_STORAGE_MODE", "value": st.storage_mode, "requires_restart": True, "note": "restic (encrypted, deduplicated) or filesystem. Existing snapshots stay in the mode they were created in."},
            {"key": "APP_PORT", "value": "see docker-compose.yml", "requires_restart": True, "note": "Published port of the web UI."},
        ],
        "security": {"session_hours": st.session_hours, "cookie_secure": st.cookie_secure, "login_max_attempts": st.login_max_attempts, "allow_production_restore": st.allow_production_restore},
    }  # fmt: skip


@router.put("/settings", tags=["settings"])
def put_app_settings(body: SettingsPatch, request: Request, s: DB, p: auth.Admin) -> dict:
    if body.defaults is not None:
        row = s.get(Setting, "defaults")
        if row:
            row.value = body.defaults
        else:
            s.add(Setting(key="defaults", value=body.defaults))
        auth.audit(s, p.name, "settings.update", "defaults", body.defaults, auth.client_ip(request))
    return {"ok": True}


@router.get("/metrics", include_in_schema=False)
def prom(request: Request) -> Response:
    """Prometheus exposition. nginx never proxies this path; it is reachable only on the internal Docker network.
    If BC_METRICS_TOKEN_FILE points at a file, a matching `Authorization: Bearer <token>` header is also required."""
    import secrets as _secrets

    tok_file = get_settings().metrics_token_file
    if tok_file is not None and tok_file.exists():
        sent = request.headers.get("authorization", "").removeprefix("Bearer ").strip()
        if not sent or not _secrets.compare_digest(sent, tok_file.read_text().strip()):
            raise HTTPException(401, "metrics token required")
    return Response(metrics.render(), media_type="text/plain; version=0.0.4")

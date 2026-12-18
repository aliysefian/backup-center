"""Backup Groups: orchestration and coverage tracking over EXISTING backup sources.

A group run enqueues one normal backup job per component (respecting dependencies), adopts a backup of the same source that is already
active instead of starting a second one, and derives its status from what the component jobs really did. There is no transactional
consistency between components, and a group has no retention of its own: every source keeps its policy, so one group can never delete
what another group still needs.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import ScheduleConfig, SourceConfig, get_settings
from ..core.db import session_scope
from ..models import TERMINAL_STATES, BackupGroup, BackupGroupComponent, BackupGroupRun, Job, Snapshot, Source
from ..models.base import utcnow
from ..scheduler.timeutil import next_occurrence_of_any
from . import jobs as jobsvc

OK_STATES = ("COMPLETED", "COMPLETED_WITH_WARNINGS")
ROLES = ("database", "files", "compose_config", "application", "other")
DONE = ("succeeded", "failed", "partial", "skipped", "cancelled")


class GroupError(ValueError):
    pass


def components_of(s: Session, group_id: str) -> list[BackupGroupComponent]:
    return list(s.scalars(select(BackupGroupComponent).where(BackupGroupComponent.group_id == group_id).order_by(BackupGroupComponent.position, BackupGroupComponent.id)))


def validate_dependencies(comps: list[BackupGroupComponent]) -> None:
    ids = {c.id for c in comps}
    for c in comps:
        bad = [d for d in c.depends_on or [] if d not in ids or d == c.id]
        if bad:
            raise GroupError(f"component {c.label or c.source_id} depends on unknown or itself: {bad}")
    seen: set[str] = set()
    remaining = {c.id: set(c.depends_on or []) for c in comps}
    while remaining:
        ready = [k for k, deps in remaining.items() if deps <= seen]
        if not ready:
            raise GroupError("component dependencies contain a cycle")
        for k in ready:
            seen.add(k)
            del remaining[k]


def set_components(s: Session, group_id: str, items: list[dict[str, Any]]) -> list[BackupGroupComponent]:
    """Replace the component list. `items`: source_id, label?, role?, required?, depends_on? (source ids). Order of `items` = position."""
    ids = [i["source_id"] for i in items]
    if len(set(ids)) != len(ids):
        raise GroupError("a source can be a component of a group only once")
    for sid in ids:
        if not s.get(Source, sid):
            raise GroupError(f"unknown source {sid!r}")
    old = {c.source_id: c for c in components_of(s, group_id)}
    keep = {i["source_id"] for i in items}
    for sid, c in old.items():
        if sid not in keep:
            s.delete(c)
    s.flush()
    by_src: dict[str, BackupGroupComponent] = {}
    for pos, i in enumerate(items):
        role = i.get("role") or "other"
        if role not in ROLES:
            raise GroupError(f"unknown role {role!r}")
        c = old.get(i["source_id"]) or BackupGroupComponent(group_id=group_id, source_id=i["source_id"], depends_on=[])
        src = s.get(Source, i["source_id"])
        c.label, c.role, c.required, c.position = i.get("label") or (src.name if src else i["source_id"]), role, bool(i.get("required", True)), pos
        s.add(c)
        by_src[i["source_id"]] = c
    s.flush()
    for i in items:
        deps = []
        for d in i.get("depends_on") or []:
            if d not in by_src:
                raise GroupError(f"dependency {d!r} is not a component of this group")
            deps.append(by_src[d].id)
        by_src[i["source_id"]].depends_on = deps
    comps = list(by_src.values())
    validate_dependencies(comps)
    s.flush()
    return comps


def next_run(group: BackupGroup, now: Any = None) -> Any:
    sch = group.schedule or {}
    if not group.enabled or not sch.get("enabled") or not sch.get("times"):
        return None
    cfg = ScheduleConfig.model_validate(sch)
    return next_occurrence_of_any(cfg.times, cfg.timezone, now or utcnow())


# ------------------------------------------------------------------------------------------------- runs
def start_run(s: Session, group: BackupGroup, *, trigger: str = "manual", requested_by: str | None = None, retry_of: str | None = None, schedule_key: str | None = None) -> BackupGroupRun:
    comps = components_of(s, group.id)
    if not comps:
        raise GroupError("the group has no components")
    if s.scalar(select(BackupGroupRun.id).where(BackupGroupRun.group_id == group.id, BackupGroupRun.state == "RUNNING")):
        raise GroupError("a run of this group is already in progress")
    prev = s.get(BackupGroupRun, retry_of) if retry_of else None
    states: dict[str, Any] = {}
    for c in comps:
        st: dict[str, Any] = {"state": "pending", "job_id": None, "snapshot_id": None, "error": None, "reused": False, "adopted": False, "source_id": c.source_id}
        if prev is not None:
            p = (prev.components or {}).get(c.id) or {}
            snap = s.get(Snapshot, p.get("snapshot_id")) if p.get("snapshot_id") else None
            if p.get("state") == "succeeded" and snap is not None and snap.status != "expired":  # reuse what already succeeded and is still valid
                st.update(state="succeeded", job_id=p.get("job_id"), snapshot_id=snap.id, reused=True)
        states[c.id] = st
    run = BackupGroupRun(group_id=group.id, trigger=trigger, schedule_key=schedule_key, retry_of=retry_of, components=states, requested_by=requested_by)
    s.add(run)
    s.flush()
    advance_run(s, run, group)
    return run


def _job_state(s: Session, job_id: str | None) -> Job | None:
    return s.get(Job, job_id) if job_id else None


def advance_run(s: Session, run: BackupGroupRun, group: BackupGroup | None = None) -> list[tuple[str, str, str, str]]:
    """Move a run forward: collect finished component jobs, start components whose dependencies succeeded, finalise. Returns the
    notifications to send once the transaction is closed: (event, title, body, dedup key)."""
    group = group or s.get(BackupGroup, run.group_id)
    assert group is not None
    comps = components_of(s, run.group_id)
    states = {k: dict(v) for k, v in (run.components or {}).items()}
    opts = group.options or {}
    notes: list[tuple[str, str, str, str]] = []
    for c in comps:
        st = states.setdefault(c.id, {"state": "pending", "job_id": None, "snapshot_id": None, "error": None, "reused": False, "adopted": False, "source_id": c.source_id})
        if st["state"] in DONE:
            continue
        job = _job_state(s, st.get("job_id"))
        if job is not None:
            if job.state in OK_STATES:
                st.update(state="succeeded", snapshot_id=job.snapshot_id, error=None)
            elif job.state in TERMINAL_STATES:
                err = job.error or {}
                partial = err.get("code") == "partial_backup" and job.snapshot_id
                st.update(state="partial" if partial else ("cancelled" if job.state == "CANCELLED" else "failed"), snapshot_id=job.snapshot_id, error=f"{err.get('code', job.state)}: {str(err.get('message', ''))[:300]}")
            else:
                st["state"] = "running"
            continue
        deps = [states[d] for d in (c.depends_on or []) if d in states]
        if any(d["state"] in ("failed", "partial", "skipped", "cancelled") for d in deps):
            st.update(state="skipped", error="a component it depends on did not succeed")
            continue
        if any(d["state"] != "succeeded" for d in deps):
            continue  # dependencies still running
        src = s.get(Source, c.source_id)
        if src is None or not src.enabled:
            st.update(state="failed" if c.required else "skipped", error="the source is missing or disabled")
            continue
        recent = int(opts.get("reuse_recent_minutes") or 0)
        if recent:
            last = s.scalars(select(Job).where(Job.source_id == c.source_id, Job.kind == "backup", Job.state.in_(OK_STATES), Job.finished_at >= utcnow() - timedelta(minutes=recent)).order_by(Job.finished_at.desc())).first()
            if last is not None:
                st.update(state="succeeded", job_id=last.id, snapshot_id=last.snapshot_id, reused=True)
                continue
        try:
            with s.begin_nested():
                j = jobsvc.enqueue(s, c.source_id, trigger="group", params={"group_run": run.id, "group": group.id}, requested_by=run.requested_by)
            st.update(state="running", job_id=j.id)
        except jobsvc.ActiveJobExists as e:
            blocker = s.get(Job, e.job_id)
            if blocker is not None and blocker.kind == "backup":  # never a second backup of the same source: follow the one that is already active
                st.update(state="running", job_id=blocker.id, adopted=True)
            # any other job (restore test, retention, ...) holds the source: try again on the next pass
    run.components = states
    if all(st["state"] in DONE for st in states.values()):
        req_bad = [c for c in comps if c.required and states[c.id]["state"] != "succeeded"]
        req_ok = [c for c in comps if c.required and states[c.id]["state"] == "succeeded"]
        opt_bad = [c for c in comps if not c.required and states[c.id]["state"] != "succeeded"]
        if not req_bad:
            run.state = "SUCCESSFUL"
        elif req_ok or any(states[c.id]["state"] == "partial" for c in req_bad):
            run.state = "PARTIALLY_SUCCESSFUL"
        else:
            run.state = "FAILED"
        run.finished_at = utcnow()
        run.summary = "; ".join([*(f"required component {c.label or c.source_id} {states[c.id]['state']}" for c in req_bad), *(f"optional component {c.label or c.source_id} {states[c.id]['state']}" for c in opt_bad)]) or "all components succeeded"
        for c in req_bad:
            notes.append(("group_component_failed", f"Backup group {group.name}: required component failed", f"{c.label or c.source_id}: {states[c.id].get('error') or states[c.id]['state']}", f"group_component_failed:{run.id}:{c.id}"))
    return notes


def advance_all() -> int:
    """Called by the scheduler on every pass: advance running group runs and start scheduled ones. Notifications go out after the commit."""
    from ..monitoring import notify

    pending: list[tuple[str, str, str, str]] = []
    started = 0
    now = utcnow()
    with session_scope() as s:
        for run in s.scalars(select(BackupGroupRun).where(BackupGroupRun.state == "RUNNING")):
            pending += advance_run(s, run)
        for g in s.scalars(select(BackupGroup).where(BackupGroup.enabled.is_(True))):
            sch = g.schedule or {}
            if not sch.get("enabled") or not sch.get("times"):
                g.next_run_at = None
                continue
            if g.next_run_at is None:
                g.next_run_at = next_run(g, now)
                continue
            if g.next_run_at > now:
                continue
            due = g.next_run_at
            g.next_run_at = next_run(g, now)
            g.last_scheduled_at = due
            key = f"group:{g.id}:{due.isoformat()}"
            if s.scalar(select(BackupGroupRun.id).where(BackupGroupRun.schedule_key == key)):
                continue
            try:
                with s.begin_nested():
                    start_run(s, g, trigger="scheduled", schedule_key=key)
                started += 1
            except GroupError:
                continue  # a run is still in progress: the next occurrence is scheduled, never a backlog
    for ev, title, body, key in pending:
        try:
            notify.notify(ev, title, body, dedup_key=key)
        except Exception:  # noqa: BLE001, S110
            pass
    return started


# ------------------------------------------------------------------------------------------------- status
def overview(s: Session, group: BackupGroup) -> dict[str, Any]:
    st = get_settings()
    now = utcnow()
    comps = components_of(s, group.id)
    runs = list(s.scalars(select(BackupGroupRun).where(BackupGroupRun.group_id == group.id).order_by(BackupGroupRun.started_at.desc()).limit(20)))
    last_run = runs[0] if runs else None
    items: list[dict[str, Any]] = []
    for c in comps:
        src = s.get(Source, c.source_id)
        cfg = SourceConfig.from_stored(src.config) if src else None
        snap = s.scalars(select(Snapshot).where(Snapshot.source_id == c.source_id, Snapshot.status != "expired").order_by(Snapshot.created_at.desc())).first()
        rpo = cfg.rpo_hours(st.freshness_hours) if cfg else st.freshness_hours
        age = (now - snap.created_at).total_seconds() if snap else None
        partial = bool(snap and (snap.application or {}).get("partial"))
        stale = age is None or age > rpo * 3600
        protected = bool(src and src.enabled and snap and not stale and not partial)
        job = s.scalars(select(Job).where(Job.source_id == c.source_id, Job.kind == "backup").order_by(Job.created_at.desc()).limit(1)).first()
        items.append({
            "id": c.id, "source_id": c.source_id, "label": c.label, "role": c.role, "required": c.required, "position": c.position, "depends_on": c.depends_on or [],
            "source_enabled": bool(src and src.enabled), "provider": cfg.application.type if cfg and cfg.application else ("postgresql" if cfg and cfg.postgresql else "files"),
            "last_snapshot_id": snap.id if snap else None, "last_backup_at": snap.created_at if snap else None, "age_seconds": age, "rpo_hours": rpo, "stale": stale, "partial": partial,
            "protected": protected, "verification_class": snap.verification_class if snap else None, "consistency_class": snap.consistency_class if snap else None,
            "last_job_state": job.state if job else None, "last_job_id": job.id if job else None,
        })  # fmt: skip
    required = [i for i in items if i["required"]]
    prot_req = [i for i in required if i["protected"]]
    if not items:
        protection = "NOT_PROTECTED"
    elif required and len(prot_req) == len(required):
        protection = "PROTECTED"
    elif prot_req or any(i["protected"] for i in items):
        protection = "PARTIALLY_PROTECTED"
    else:
        protection = "NOT_PROTECTED"
    running = last_run is not None and last_run.state == "RUNNING"
    stale_any = any(i["stale"] for i in required)
    unverified = [i for i in required if i["role"] == "database" and i["protected"] and i["verification_class"] != "RESTORE_VERIFIED"]
    status = "RUNNING" if running else (last_run.state if last_run else "NOT_RUN")
    gaps = [f"{i['label']}: " + ("source disabled" if not i["source_enabled"] else "no backup" if i["last_snapshot_id"] is None else "partial backup" if i["partial"] else "backup older than the RPO" if i["stale"] else "not protected") for i in required if not i["protected"]]
    return {
        "id": group.id, "name": group.name, "description": group.description, "server_id": group.server_id, "compose_project": group.compose_project, "enabled": group.enabled,
        "schedule": group.schedule or {}, "options": group.options or {}, "next_run_at": group.next_run_at, "components": items, "protection": protection, "execution": status,
        "stale": stale_any, "verification_required": bool(unverified) and protection == "PROTECTED", "coverage_gaps": gaps,
        "last_successful_run_at": next((r.finished_at for r in runs if r.state == "SUCCESSFUL"), None),
        "last_run": run_out(last_run) if last_run else None,
        "recovery_readiness": "ready" if protection == "PROTECTED" and not unverified else ("ready_with_gaps" if protection != "NOT_PROTECTED" else "not_ready"),
        "note": "A group coordinates its components; it does not make them transactionally consistent with each other.",
    }  # fmt: skip


def run_out(r: BackupGroupRun) -> dict[str, Any]:
    return {"id": r.id, "group_id": r.group_id, "trigger": r.trigger, "retry_of": r.retry_of, "state": r.state, "components": r.components, "requested_by": r.requested_by,
            "started_at": r.started_at, "finished_at": r.finished_at, "summary": r.summary}  # fmt: skip


def new_group(s: Session, *, id_: str, name: str, **kw: Any) -> BackupGroup:
    g = BackupGroup(id=id_, name=name, description=kw.get("description", ""), server_id=kw.get("server_id"), compose_project=kw.get("compose_project"), enabled=kw.get("enabled", True),
                    schedule=kw.get("schedule") or {}, options=kw.get("options") or {})  # fmt: skip
    s.add(g)
    s.flush()
    return g


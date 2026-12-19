"""Backup Groups: dependency order, adoption of active jobs, partial failure, retry with reuse (critical scenario C), schedule, status."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from conftest import login
from sqlalchemy import select

from backup_center.core.config import SourceConfig
from backup_center.core.db import session_scope
from backup_center.models import BackupGroup, BackupGroupRun, Job, Snapshot
from backup_center.models.base import new_id, utcnow
from backup_center.services import groups as gsvc
from backup_center.services import jobs as jobsvc
from backup_center.services.sources import upsert_source

SSH = {"host": "prod.example.com", "username": "u", "private_key_path": "/tmp/k", "known_hosts_path": "/tmp/kh"}  # noqa: S108


def mk(id_: str, **sections: Any) -> None:
    with session_scope() as s:
        upsert_source(s, SourceConfig.model_validate({"id": id_, "name": id_.upper(), "ssh": SSH, **sections}), "t")


@pytest.fixture()
def world(env):
    mk("db", application={"type": "postgresql_logical", "container": "pg", "username": "bk", "databases": ["app"]})
    mk("media", directories=[{"name": "media", "remote_path": "/srv/media/"}])
    mk("cfg", application={"type": "compose_config", "project": "sport", "config_files": ["/srv/app/compose.yml"]})
    mk("cache", directories=[{"name": "cache", "remote_path": "/srv/cache/"}])
    with session_scope() as s:
        g = gsvc.new_group(s, id_="sport", name="Sport production", server_id="srv", compose_project="sport", options={})
        gsvc.set_components(s, "sport", [
            {"source_id": "db", "role": "database", "required": True},
            {"source_id": "media", "role": "files", "required": True, "depends_on": ["db"]},
            {"source_id": "cfg", "role": "compose_config", "required": True},
            {"source_id": "cache", "role": "files", "required": False},
        ])  # fmt: skip
        assert g.id == "sport"
    return "sport"


def finish(job_id: str, state: str = "COMPLETED", *, snapshot: bool = True, error: dict[str, Any] | None = None, applic: dict | None = None) -> str | None:
    with session_scope() as s:
        job = s.get(Job, job_id)
        sid = None
        if snapshot:
            snap = Snapshot(source_id=job.source_id, job_id=job.id, created_at=utcnow(), storage_mode="filesystem", verified_path=f"x/{job.id}", logical_size=10, file_count=1, application=applic)
            s.add(snap)
            s.flush()
            sid = snap.id
            job.snapshot_id = sid
        job.state, job.finished_at, job.error = state, utcnow(), error
        return sid


def tick() -> None:
    gsvc.advance_all()


def run_state(run_id: str) -> dict[str, Any]:
    with session_scope() as s:
        r = s.get(BackupGroupRun, run_id)
        return {"state": r.state, "components": {k: dict(v) for k, v in r.components.items()}, "summary": r.summary}


def comp_ids(gid: str = "sport") -> dict[str, str]:
    with session_scope() as s:
        return {c.source_id: c.id for c in gsvc.components_of(s, gid)}


def start(gid: str = "sport", **kw: Any) -> str:
    with session_scope() as s:
        return gsvc.start_run(s, s.get(BackupGroup, gid), **kw).id


def job_of(run_id: str, source: str) -> str:
    return run_state(run_id)["components"][comp_ids()[source]]["job_id"]


def test_first_wave_respects_dependencies(world):
    rid = start()
    st = run_state(rid)["components"]
    ids = comp_ids()
    assert st[ids["db"]]["state"] == "running" and st[ids["cfg"]]["state"] == "running" and st[ids["cache"]]["state"] == "running"
    assert st[ids["media"]]["state"] == "pending"  # waits for the database component
    finish(job_of(rid, "db"))
    tick()
    assert run_state(rid)["components"][ids["media"]]["state"] == "running"


def test_all_components_succeed_gives_successful_and_protected(world):
    rid = start()
    for src in ("db", "cfg", "cache"):
        finish(job_of(rid, src))
    tick()
    finish(job_of(rid, "media"))
    tick()
    r = run_state(rid)
    assert r["state"] == "SUCCESSFUL" and r["summary"] == "all components succeeded"
    with session_scope() as s:
        o = gsvc.overview(s, s.get(BackupGroup, "sport"))
    assert o["protection"] == "PROTECTED" and o["execution"] == "SUCCESSFUL" and o["coverage_gaps"] == []
    assert o["verification_required"] is True  # protected but the database component is not restore verified


def test_required_failure_is_never_reported_as_success_and_retry_reuses_what_worked(world, monkeypatch):
    """Critical scenario C."""
    from backup_center.monitoring import notify

    sent: list[tuple[str, str]] = []
    monkeypatch.setattr(notify, "notify", lambda ev, title, body, **kw: sent.append((ev, kw.get("dedup_key", ""))) or True)
    rid = start()
    ids = comp_ids()
    db_snap = finish(job_of(rid, "db"))
    cfg_snap = finish(job_of(rid, "cfg"))
    finish(job_of(rid, "cache"), "FAILED", snapshot=False, error={"code": "x", "message": "optional failed"})
    tick()
    finish(job_of(rid, "media"), "FAILED", snapshot=False, error={"code": "preflight_source", "message": "rsync: permission denied"})
    tick()
    r = run_state(rid)
    assert r["state"] == "PARTIALLY_SUCCESSFUL" and "required component MEDIA failed" in r["summary"] and "optional component CACHE failed" in r["summary"]
    assert [e for e, _ in sent] == ["group_component_failed"] and sent[0][1].endswith(ids["media"])  # one notification for the REQUIRED failure only
    with session_scope() as s:
        o = gsvc.overview(s, s.get(BackupGroup, "sport"))
    assert o["execution"] == "PARTIALLY_SUCCESSFUL" and o["protection"] == "PARTIALLY_PROTECTED" and any("MEDIA" in g for g in o["coverage_gaps"])
    jobs_before = {j.source_id for j in _all_jobs()}
    # retry: db and cfg are reused (valid snapshots), only media (and the optional cache) run again
    with session_scope() as s:
        retry = gsvc.start_run(s, s.get(BackupGroup, "sport"), trigger="retry", retry_of=rid).id
    st = run_state(retry)["components"]
    assert st[ids["db"]]["reused"] is True and st[ids["db"]]["snapshot_id"] == db_snap and st[ids["cfg"]]["reused"] is True and st[ids["cfg"]]["snapshot_id"] == cfg_snap
    new_jobs = [j for j in _all_jobs() if j.params.get("group_run") == retry]
    assert {j.source_id for j in new_jobs} == {"media", "cache"}  # no second pg backup, no second configuration backup
    assert jobs_before >= {"db", "cfg"}
    for j in new_jobs:
        finish(j.id)
    tick()
    assert run_state(retry)["state"] == "SUCCESSFUL"


def _all_jobs() -> list[Job]:
    with session_scope() as s:
        rows = s.scalars(select(Job)).all()
        s.expunge_all()
        return list(rows)


def test_active_backup_of_the_same_source_is_adopted_not_duplicated(world):
    with session_scope() as s:
        existing = jobsvc.enqueue(s, "db", trigger="scheduled").id
    rid = start()
    c = run_state(rid)["components"][comp_ids()["db"]]
    assert c["job_id"] == existing and c["adopted"] is True
    assert sum(1 for j in _all_jobs() if j.source_id == "db" and j.kind == "backup") == 1  # never two backups of one source at once


def test_failed_dependency_skips_dependents_and_a_partial_database_backup_is_not_success(world):
    rid = start()
    sid = finish(job_of(rid, "db"), "FAILED", snapshot=True, error={"code": "partial_backup", "message": "partial backup: 1 required component(s) failed (b: permission denied)"})
    finish(job_of(rid, "cfg"))
    finish(job_of(rid, "cache"))
    tick()
    r = run_state(rid)
    ids = comp_ids()
    assert r["components"][ids["db"]]["state"] == "partial" and r["components"][ids["db"]]["snapshot_id"] == sid
    assert r["components"][ids["media"]]["state"] == "skipped" and r["state"] == "PARTIALLY_SUCCESSFUL"


def test_dependency_cycles_and_unknown_sources_are_rejected(world):
    with session_scope() as s:
        with pytest.raises(gsvc.GroupError, match="cycle"):
            gsvc.set_components(s, "sport", [{"source_id": "db", "depends_on": ["media"]}, {"source_id": "media", "depends_on": ["db"]}])
    with session_scope() as s:
        with pytest.raises(gsvc.GroupError, match="unknown source"):
            gsvc.set_components(s, "sport", [{"source_id": "nope"}])
    with session_scope() as s:
        with pytest.raises(gsvc.GroupError, match="only once"):
            gsvc.set_components(s, "sport", [{"source_id": "db"}, {"source_id": "db"}])


def test_only_one_run_at_a_time_and_scheduled_runs_do_not_pile_up(world):
    start()
    with session_scope() as s:
        with pytest.raises(gsvc.GroupError, match="in progress"):
            gsvc.start_run(s, s.get(BackupGroup, "sport"))
        g = s.get(BackupGroup, "sport")
        g.schedule = {"enabled": True, "times": ["03:00"], "timezone": "UTC", "misfire_policy": "run_once"}
        g.next_run_at = utcnow() - timedelta(minutes=1)
    assert gsvc.advance_all() == 0  # the running run blocks it; the next occurrence is scheduled, no backlog
    with session_scope() as s:
        assert s.get(BackupGroup, "sport").next_run_at > utcnow()


def test_scheduled_run_starts_once(world):
    with session_scope() as s:
        g = s.get(BackupGroup, "sport")
        g.schedule = {"enabled": True, "times": ["03:00"], "timezone": "UTC", "misfire_policy": "run_once"}
        g.next_run_at = utcnow() - timedelta(minutes=1)
    assert gsvc.advance_all() == 1
    assert gsvc.advance_all() == 0
    with session_scope() as s:
        runs = s.scalars(select(BackupGroupRun)).all()
        assert len(runs) == 1 and runs[0].trigger == "scheduled" and runs[0].schedule_key.startswith("group:sport:")


def test_stale_and_never_backed_up_components_show_as_gaps(world):
    with session_scope() as s:
        o = gsvc.overview(s, s.get(BackupGroup, "sport"))
    assert o["protection"] == "NOT_PROTECTED" and o["execution"] == "NOT_RUN" and len(o["coverage_gaps"]) == 3  # the three REQUIRED components
    rid = start()
    for src in ("db", "cfg", "cache"):
        finish(job_of(rid, src))
    tick()
    finish(job_of(rid, "media"))
    tick()
    with session_scope() as s:
        s.query(Snapshot).filter(Snapshot.source_id == "media").update({"created_at": utcnow() - timedelta(days=5)})
        o = gsvc.overview(s, s.get(BackupGroup, "sport"))
    assert o["protection"] == "PARTIALLY_PROTECTED" and o["stale"] is True and any("older than the RPO" in g for g in o["coverage_gaps"])


def test_group_has_no_retention_of_its_own_and_deleting_it_keeps_sources(world, client):
    admin = login(client, "admin")
    assert client.delete("/api/v1/groups/sport", headers=admin).status_code == 204
    with session_scope() as s:
        assert gsvc.components_of(s, "sport") == [] and s.get(BackupGroup, "sport") is None
    assert client.get("/api/v1/sources/db", headers=admin).status_code == 200  # the source (and its snapshots / retention) is untouched


def test_group_api_permissions_and_validation(world, client):
    viewer = login(client, "viewer")
    assert client.get("/api/v1/groups", headers=viewer).json()["items"][0]["id"] == "sport"
    assert client.post("/api/v1/groups/sport/run", headers=viewer).status_code == 403
    client.cookies.clear()
    op = login(client, "op")
    r = client.post("/api/v1/groups/sport/run", headers=op)
    assert r.status_code == 202 and r.json()["state"] == "RUNNING"
    assert client.post("/api/v1/groups/sport/run", headers=op).status_code == 409
    assert client.post("/api/v1/groups", json={"id": "x", "name": "x"}, headers=op).status_code == 403
    client.cookies.clear()
    admin = login(client, "admin")
    assert client.post("/api/v1/groups", json={"id": "bad id", "name": "x"}, headers=admin).status_code == 422
    body = {"id": "g2", "name": "G2", "components": [{"source_id": "db", "role": "database"}, {"source_id": "media", "depends_on": ["db"]}], "schedule": {"enabled": True, "times": ["04:00"], "timezone": "UTC"}}
    r = client.post("/api/v1/groups", json=body, headers=admin)
    assert r.status_code == 201 and [c["source_id"] for c in r.json()["components"]] == ["db", "media"] and r.json()["next_run_at"] is not None
    assert client.post("/api/v1/groups", json={**body, "id": "g3", "components": [{"source_id": "ghost"}]}, headers=admin).status_code == 422
    assert client.delete("/api/v1/sources/db", headers=admin).status_code == 409  # still a component of a group
    assert new_id()

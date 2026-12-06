from datetime import timedelta

from conftest import login

from backup_center.core.config import ObjectivesConfig, SourceConfig
from backup_center.core.db import session_scope
from backup_center.models import CloudRecoveryJob, Snapshot, StorageRepository, Verification
from backup_center.models.base import utcnow
from backup_center.services import cloud_recovery


def test_objectives_default_to_global_freshness(source):
    assert source.objectives == ObjectivesConfig() and source.rpo_hours(30) == 30
    cfg = SourceConfig.model_validate({**source.model_dump(), "objectives": {"rpo_hours": 6, "rto_minutes": 45}})
    assert cfg.rpo_hours(30) == 6 and cfg.objectives.rto_minutes == 45


def _repo_job(s, source_id, kind="RECOVER"):
    repo = s.query(StorageRepository).first()
    if repo is None:
        repo = StorageRepository(name="r", provider="aws", bucket="b", region="us-east-1", enabled=True, assignments={source_id: ["*"]})
        s.add(repo)
        s.flush()
    snap = Snapshot(source_id=source_id, job_id=f"j-{kind}", created_at=utcnow(), storage_mode="filesystem", verified_path="x", logical_size=1)
    s.add(snap)
    s.flush()
    job = CloudRecoveryJob(repository_id=repo.id, snapshot_id=snap.id, kind=kind, state="RUNNING", lease_owner="w1", started_at=utcnow() - timedelta(seconds=90))
    s.add(job)
    s.flush()
    return job.id


def test_recover_job_leaves_drill_evidence(env, source):
    with session_scope() as s:
        jid = _repo_job(s, source.id)
    cloud_recovery.finish(jid, "w1", result={"restore_tests": [{"status": "passed"}], "files": 1})
    with session_scope() as s:
        v = s.query(Verification).filter_by(kind="recovery_drill").one()
        assert (v.status, v.source_id) == ("passed", source.id)
        assert 80 <= v.details["duration_s"] <= 120 and v.details["databases_restored"] == 1


def test_failed_recover_and_verify_jobs(env, source):
    with session_scope() as s:
        jid = _repo_job(s, source.id)
        vid = _repo_job(s, source.id, kind="VERIFY")
    cloud_recovery.finish(jid, "w1", error=RuntimeError("boom"))
    cloud_recovery.finish(vid, "w1", result={"ok": True})
    with session_scope() as s:
        drills = s.query(Verification).filter_by(kind="recovery_drill").all()
        assert [d.status for d in drills] == ["failed"]  # VERIFY jobs are not drills


def test_dashboard_reports_objectives_and_failed_drill(client, source):
    admin = login(client, "admin")
    with session_scope() as s:
        s.add(Snapshot(source_id=source.id, job_id="j9", created_at=utcnow(), storage_mode="filesystem", verified_path="x", logical_size=1,
                       verification={"restore_test_status": "passed"}))
        s.add(Verification(source_id=source.id, kind="restore_test", status="passed", details={"results": [{"duration_s": 12.5}]}))
    src = client.get("/api/v1/dashboard", headers=admin).json()["sources"][0]
    assert src["protection"] == "protected" and src["objectives"]["observed_rto_seconds"] == 12.5 and src["last_drill"] is None
    with session_scope() as s:
        s.add(Verification(source_id=source.id, kind="recovery_drill", status="failed", finished_at=utcnow(), details={"duration_s": 3}))
    src = client.get("/api/v1/dashboard", headers=admin).json()["sources"][0]
    assert src["protection"] == "at_risk" and src["last_drill"]["status"] == "failed"


def test_offsite_stale_alert_only_after_the_limit(env, source):
    from backup_center.models import AlertState
    from backup_center.scheduler.service import Scheduler

    with session_scope() as s:
        repo = StorageRepository(name="off", provider="aws", bucket="b", region="us-east-1", enabled=True, assignments={source.id: ["*"]})
        s.add(repo)
        s.flush()
        rid = repo.id
    Scheduler().maintenance()
    with session_scope() as s:  # brand new repository: it still has the full limit for its first copy
        assert s.get(AlertState, f"offsite_stale:{rid}") is None
        s.get(StorageRepository, rid).created_at = utcnow() - timedelta(hours=100)
    Scheduler().maintenance()
    with session_scope() as s:
        assert s.get(AlertState, f"offsite_stale:{rid}").active

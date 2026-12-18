from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from backup_center.core.db import session_scope
from backup_center.models import Job, JobTransition, Source
from backup_center.models.base import utcnow
from backup_center.scheduler.service import Scheduler
from backup_center.scheduler.timeutil import next_occurrence
from backup_center.services import jobs as jobsvc


def test_next_occurrence_timezone():
    # 03:00 Asia/Tehran (UTC+3:30, no DST since 2022) == 23:30 UTC previous day
    after = datetime(2026, 11, 27, 12, 0, tzinfo=UTC)
    n = next_occurrence("03:00", "Asia/Tehran", after)
    assert n == datetime(2026, 11, 27, 23, 30, tzinfo=UTC)
    # strictly after: asking at the exact instant gives the next day
    assert next_occurrence("03:00", "Asia/Tehran", n) == n + timedelta(days=1)


def test_next_occurrence_dst_aware():
    # Europe/Berlin leaves DST on 2026-10-25: 03:00 local is UTC+1 afterwards, UTC+2 before
    before = next_occurrence("03:00", "Europe/Berlin", datetime(2026, 10, 20, 12, 0, tzinfo=UTC))
    after = next_occurrence("03:00", "Europe/Berlin", datetime(2026, 10, 26, 12, 0, tzinfo=UTC))
    assert before.hour == 1 and after.hour == 2


def test_enqueue_and_exclusive_per_source(source):
    with session_scope() as s:
        j = jobsvc.enqueue(s, source.id)
        assert j.state == "QUEUED"
    with pytest.raises(jobsvc.ActiveJobExists), session_scope() as s:
        jobsvc.enqueue(s, source.id)
    # connection tests do not conflict with backups
    with session_scope() as s:
        jobsvc.enqueue(s, source.id, kind="connection_test")


def test_claim_is_transactional_and_persists_transitions(source):
    with session_scope() as s:
        jid = jobsvc.enqueue(s, source.id).id
    a = jobsvc.claim_next("worker-a")
    b = jobsvc.claim_next("worker-b")
    assert a == jid and b is None
    with session_scope() as s:
        job = s.get(Job, jid)
        assert job.state == "PREFLIGHT" and job.lease_owner == "worker-a" and job.attempt == 1
        assert [t.to_state for t in s.scalars(select(JobTransition).where(JobTransition.job_id == jid).order_by(JobTransition.id))] == ["QUEUED", "PREFLIGHT"]


def test_max_parallel_respected(source, monkeypatch):
    from conftest import SRC_YAML

    from backup_center.core.config import SourceConfig
    from backup_center.services.sources import upsert_source

    cfg2 = SourceConfig.model_validate({**SRC_YAML, "id": "other"})
    with session_scope() as s:
        upsert_source(s, cfg2, "t")
        jobsvc.enqueue(s, source.id)
        jobsvc.enqueue(s, "other")
    assert jobsvc.claim_next("w1")
    assert jobsvc.claim_next("w2") is None  # MAX_PARALLEL_JOBS=1


def test_stale_lease_recovery_requeues_then_fails(source, env):
    with session_scope() as s:
        jid = jobsvc.enqueue(s, source.id).id
    jobsvc.claim_next("dead-worker")
    with session_scope() as s:
        s.get(Job, jid).lease_expires_at = utcnow() - timedelta(seconds=5)
    assert jobsvc.recover_stale() == [jid]
    with session_scope() as s:
        j = s.get(Job, jid)
        assert j.state == "QUEUED" and j.lease_owner is None
        trans = [t.to_state for t in s.scalars(select(JobTransition).where(JobTransition.job_id == jid).order_by(JobTransition.id))]
        assert "INTERRUPTED" in trans
        j.attempt = env.retry_attempts + 5  # exhausted
        j.state, j.lease_expires_at = "FILE_TRANSFER", utcnow() - timedelta(seconds=1)
    jobsvc.recover_stale()
    with session_scope() as s:
        assert s.get(Job, jid).state == "FAILED"


def test_cancel_queued_and_running(source):
    with session_scope() as s:
        jid = jobsvc.enqueue(s, source.id).id
        assert jobsvc.request_cancel(s, jid).state == "CANCELLED"
    with session_scope() as s:
        j2 = jobsvc.enqueue(s, source.id).id
    jobsvc.claim_next("w")
    with session_scope() as s:
        j = jobsvc.request_cancel(s, j2)
        assert j.cancel_requested and j.state == "PREFLIGHT"  # worker stops at next checkpoint


def test_backoff_grows_with_jitter(env):
    d = [jobsvc.backoff_seconds(i) for i in (1, 2, 3, 4)]
    assert all(d[i] < d[i + 1] * 1.5 for i in range(3))
    assert 0.8 * env.retry_base_seconds <= d[0] <= 1.2 * env.retry_base_seconds
    assert jobsvc.backoff_seconds(30) <= 3600 * 1.2


def test_scheduler_enqueues_once_and_advances(source):
    sch = Scheduler()
    assert sch.tick()["enqueued"] == []  # first tick computes next_run_at
    with session_scope() as s:
        src = s.get(Source, source.id)
        assert src.next_run_at > utcnow()
        src.next_run_at = utcnow() - timedelta(minutes=2)
    r = sch.tick()
    assert len(r["enqueued"]) == 1
    with session_scope() as s:
        assert s.get(Source, source.id).next_run_at > utcnow()
        assert s.get(Job, r["enqueued"][0]).trigger == "scheduled"
    assert Scheduler().tick()["enqueued"] == []  # a second tick/leader does not duplicate


def test_scheduler_no_backlog_after_long_downtime(source):
    with session_scope() as s:
        s.get(Source, source.id).next_run_at = utcnow() - timedelta(days=9)
    r = Scheduler().tick()
    assert len(r["enqueued"]) == 1  # a single catch-up job, not nine
    with session_scope() as s:
        assert s.scalar(select(Job).where(Job.params["misfire"].as_boolean())) is not None


def test_misfire_skip_policy(source):
    from backup_center.core.config import SourceConfig

    with session_scope() as s:
        src = s.get(Source, source.id)
        cfg = dict(src.config)
        cfg["schedule"] = {**cfg["schedule"], "misfire_policy": "skip"}
        src.config = cfg
        src.next_run_at = utcnow() - timedelta(days=2)
    SourceConfig.model_validate(cfg)
    r = Scheduler().tick()
    assert r["enqueued"] == [] and r["skipped"] == [source.id]


def test_scheduler_leader_lock(source):
    a, b = Scheduler(), Scheduler()
    assert a.acquire_leadership() is True
    assert b.acquire_leadership() is False
    assert b.tick()["leader"] is False
    a.release()
    assert b.acquire_leadership() is True


def test_scheduled_backup_is_deferred_not_lost_while_maintenance_job_runs(source):
    with session_scope() as s:
        jobsvc.enqueue(s, source.id, kind="repository_check", trigger="scheduled", params={"level": "metadata"})
        s.get(Source, source.id).next_run_at = utcnow() - timedelta(minutes=1)
    sch = Scheduler()
    r = sch.tick()
    assert r["enqueued"] == [] and r.get("deferred") == [source.id]
    with session_scope() as s:
        assert s.get(Source, source.id).next_run_at < utcnow()  # still due: retried on the next tick
        for j in s.scalars(select(Job).where(Job.kind == "repository_check")):
            jobsvc.transition(s, j, "COMPLETED")
    assert len(sch.tick()["enqueued"]) == 1


def test_defaults_follow_environment(monkeypatch, env):
    from backup_center.core import config
    from backup_center.core.config import RetentionConfig, ScheduleConfig

    monkeypatch.setenv("BC_BACKUP_SCHEDULE", "01:30")
    monkeypatch.setenv("BC_RETENTION_DAILY", "5")
    monkeypatch.setenv("BC_TIMEZONE", "Europe/Berlin")
    config.reset_settings_cache()
    assert ScheduleConfig().times == ["01:30"] and ScheduleConfig().timezone == "Europe/Berlin"
    assert RetentionConfig().daily == 5 and RetentionConfig(daily=9).daily == 9


def test_rebuild_snapshot_index_only_trusts_signed_manifests(env, tmp_path):
    from datetime import UTC, datetime

    from backup_center.models import Snapshot, SnapshotFile
    from backup_center.services.bootstrap import rebuild_snapshot_index
    from backup_center.verification import manifest as mf

    def publish(rel: str, job: str, tamper: bool = False):
        d = env.verified_dir / rel
        d.mkdir(parents=True)
        m = mf.build_manifest(job_id=job, source_id="s1", created_at=datetime.now(UTC), consistency_mode="best_effort", guarantees="g", config_revision=1,
                              files=[{"path": "databases/a.dump", "resource": "a", "size_bytes": 3, "source_sha256": "a" * 64, "destination_sha256": "a" * 64, "verified": True}],
                              verification={"checksum_passed": True}, resources=[], storage_mode="filesystem", warnings=[])  # fmt: skip
        mf.write_manifest(d, m)
        if tamper:
            (d / "manifest.json").write_text((d / "manifest.json").read_text().replace('"size_bytes": 3', '"size_bytes": 3000'))

    publish("s1/2026/11/27/010101-job-good", "job-good")
    publish("s1/2026/11/27/020202-job-bad", "job-bad", tamper=True)
    res = rebuild_snapshot_index(env)
    assert res["imported"] == 1 and len(res["rejected"]) == 1
    assert rebuild_snapshot_index(env)["already_indexed"] == 1  # idempotent
    with session_scope() as s:
        snaps = s.scalars(select(Snapshot)).all()
        assert [x.job_id for x in snaps] == ["job-good"]
        assert s.scalars(select(SnapshotFile)).one().path == "databases/a.dump"


def test_schedule_accepts_legacy_time_and_normalises_times():
    from backup_center.core.config import ScheduleConfig

    assert ScheduleConfig(time="03:00:00", timezone="UTC").times == ["03:00"]
    assert ScheduleConfig(times=["15:00", "03:00", "15:00"], timezone="UTC").times == ["03:00", "15:00"]
    with pytest.raises(ValueError):
        ScheduleConfig(time="03:00", times=["04:00"], timezone="UTC")
    with pytest.raises(ValueError):
        ScheduleConfig(times=[], timezone="UTC")


def test_next_occurrence_of_any_picks_earliest_slot():
    from datetime import UTC, datetime

    from backup_center.scheduler.timeutil import next_occurrence_of_any

    times = ["03:00", "15:00", "21:30"]
    assert next_occurrence_of_any(times, "UTC", datetime(2026, 1, 1, 2, 0, tzinfo=UTC)) == datetime(2026, 1, 1, 3, 0, tzinfo=UTC)
    assert next_occurrence_of_any(times, "UTC", datetime(2026, 1, 1, 3, 0, tzinfo=UTC)) == datetime(2026, 1, 1, 15, 0, tzinfo=UTC)
    assert next_occurrence_of_any(times, "UTC", datetime(2026, 1, 1, 22, 0, tzinfo=UTC)) == datetime(2026, 1, 2, 3, 0, tzinfo=UTC)


def test_read_only_discovery_jobs_do_not_conflict_with_an_active_backup(source):
    """Migration 0009: discovery runs while a backup is active, but two backups (or a backup and a restore test) still cannot."""
    from sqlalchemy.exc import IntegrityError

    with session_scope() as s:
        jobsvc.enqueue(s, source.id)
    with session_scope() as s:
        assert jobsvc.enqueue(s, source.id, kind="infra_discovery").kind == "infra_discovery"
        assert jobsvc.enqueue(s, source.id, kind="app_discovery").kind == "app_discovery"
    with pytest.raises(jobsvc.ActiveJobExists), session_scope() as s:
        jobsvc.enqueue(s, source.id, kind="restore_test")
    # the database itself is the backstop: bypass the service check and try to insert a second active backup
    with pytest.raises(IntegrityError), session_scope() as s:
        s.add(Job(kind="backup", source_id=source.id, state="QUEUED"))
        s.flush()

"""Resource-aware scheduling: per-server concurrency, windows, priority, jitter, deferral without starvation, transfer bandwidth."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from backup_center.core.config import ServerPolicy, SourceConfig
from backup_center.core.db import session_scope
from backup_center.models import InfraServer, Job
from backup_center.models.base import utcnow
from backup_center.services import infrastructure as infra
from backup_center.services import jobs as jobsvc
from backup_center.services import policy as pol
from backup_center.services.sources import upsert_source

SSH = {"host": "prod.example.com", "username": "u", "private_key_path": "/tmp/k", "known_hosts_path": "/tmp/kh"}  # noqa: S108


def mk(id_: str, host: str = "prod.example.com", **sections) -> None:
    sections = sections or {"directories": [{"name": "d", "remote_path": "/srv/d/"}]}
    with session_scope() as s:
        upsert_source(s, SourceConfig.model_validate({"id": id_, "name": id_, "ssh": {**SSH, "host": host}, **sections}), "t")


def server(**policy) -> None:
    with session_scope() as s:
        row = infra.ensure_server(s, "srv", "Server", "a")
        row.policy = ServerPolicy(**policy).model_dump(exclude_none=True)


@pytest.fixture()
def hosts(env, monkeypatch):
    from backup_center.core import config

    monkeypatch.setenv("BC_MAX_PARALLEL_JOBS", "8")  # the global limit is not what is under test
    config.reset_settings_cache()
    for i in "abc":
        mk(i)
    mk("other", host="other.example.com")


def enqueue(source: str, **kw) -> str:
    with session_scope() as s:
        return jobsvc.enqueue(s, source, **kw).id


def state(jid: str) -> tuple[str, str | None]:
    with session_scope() as s:
        j = s.get(Job, jid)
        return j.state, j.deferral_reason


def test_without_a_policy_behaviour_is_unchanged(hosts):
    ids = [enqueue(i) for i in "abc"]
    assert [jobsvc.claim_next("w") for _ in range(3)] == ids


def test_server_concurrency_limit_holds_back_extra_jobs_but_not_other_servers(hosts):
    server(max_concurrent_backups=1)
    a, b, other = enqueue("a"), enqueue("b"), enqueue("other")
    assert jobsvc.claim_next("w1") == a
    assert jobsvc.claim_next("w2") == other  # another server is not limited by this one
    assert jobsvc.claim_next("w3") is None
    st, why = state(b)
    assert st == "QUEUED" and why == "1 backup(s) already running on this server (limit 1)"  # the reason is visible
    with session_scope() as s:
        jobsvc.transition(s, s.get(Job, a), "COMPLETED", "done")
    assert jobsvc.claim_next("w4") == b
    assert state(b)[1] is None


def test_database_backup_limit_only_counts_database_jobs(hosts):
    mk("pg1", application={"type": "postgresql_logical", "container": "p1", "username": "u", "databases": ["x"]})
    mk("pg2", application={"type": "postgresql_logical", "container": "p2", "username": "u", "databases": ["x"]})
    server(max_concurrent_database_backups=1)
    p1, p2, f = enqueue("pg1"), enqueue("pg2"), enqueue("a")
    assert jobsvc.claim_next("w") == p1
    assert jobsvc.claim_next("w") == f  # a files backup is not a database backup
    assert jobsvc.claim_next("w") is None
    assert "database backup(s)" in (state(p2)[1] or "")


def test_priority_orders_the_queue_within_a_server(hosts):
    server(priority=0)
    first, second = enqueue("a"), enqueue("b")
    with session_scope() as s:
        s.get(InfraServer, "srv").policy = {"priority": 5}
    # both belong to the same server so they share the priority; the older one still goes first
    assert jobsvc.claim_next("w") == first and jobsvc.claim_next("w") == second


def test_window_applies_to_scheduled_jobs_only(hosts):
    now = utcnow()
    inside = (now - timedelta(hours=1)).astimezone(UTC).strftime("%H:%M"), (now + timedelta(hours=1)).astimezone(UTC).strftime("%H:%M")
    server(window_start=inside[1], window_end=(now + timedelta(hours=3)).strftime("%H:%M"), window_timezone="UTC")  # window starts in the future
    sched, manual = enqueue("a", trigger="scheduled"), enqueue("b", trigger="manual")
    assert jobsvc.claim_next("w") == manual  # an operator's manual run is not held back
    assert jobsvc.claim_next("w") is None and "outside the backup window" in (state(sched)[1] or "")
    assert pol.in_window(ServerPolicy(window_start="22:00", window_end="05:00", window_timezone="UTC"), datetime(2026, 1, 1, 23, 30, tzinfo=UTC)) is True  # wraps midnight
    assert pol.in_window(ServerPolicy(window_start="22:00", window_end="05:00", window_timezone="UTC"), datetime(2026, 1, 1, 12, 0, tzinfo=UTC)) is False


def test_load_and_disk_conditions(hosts):
    p = ServerPolicy(defer_on_high_load=True, load_threshold=1.5, min_free_disk_percent=15)
    assert pol.remote_conditions(p, {"load1": 8.0, "cpus": 4, "free_percent": 50}) is not None  # 2.0 per CPU > 1.5
    assert pol.remote_conditions(p, {"load1": 4.0, "cpus": 4, "free_percent": 50}) is None
    assert "free on the staging filesystem" in (pol.remote_conditions(p, {"load1": 0.1, "cpus": 4, "free_percent": 9.5}) or "")


def test_deferral_is_bounded_so_a_backup_is_never_starved(hosts):
    p = ServerPolicy(defer_on_high_load=True, load_threshold=1.0, max_deferral_minutes=60)
    j = Job(params={"first_deferred_at": (utcnow() - timedelta(minutes=61)).isoformat()})
    assert pol.deferral_exhausted(j, p, utcnow()) is True
    assert pol.deferral_exhausted(Job(params={"first_deferred_at": (utcnow() - timedelta(minutes=5)).isoformat()}), p, utcnow()) is False
    assert pol.deferral_exhausted(Job(params={}), p, utcnow()) is False


def test_worker_defers_without_consuming_a_retry_and_notifies_once(hosts, monkeypatch):
    from backup_center.core.config import get_settings
    from backup_center.monitoring import notify
    from backup_center.worker.context import JobContext
    from backup_center.worker.runner import Worker

    sent: list[str] = []
    monkeypatch.setattr(notify, "notify", lambda ev, *a, **k: sent.append(ev) or True)
    jid = enqueue("a")
    jobsvc.claim_next("w")
    cfg = SourceConfig.model_validate({"id": "a", "name": "a", "ssh": SSH, "directories": [{"name": "d", "remote_path": "/srv/d/"}]})
    ctx = JobContext(jid, "w", get_settings(), cfg, 1)
    Worker()._finish_deferred(ctx, pol.Deferred("load average 9.00 on 4 CPU(s) is above the threshold 1.5", 120))
    with session_scope() as s:
        j = s.get(Job, jid)
        assert j.state == "QUEUED" and j.attempt == 0 and j.retry_count == 0 and j.available_at > utcnow() and "load average" in j.deferral_reason
        assert j.params["first_deferred_at"] and j.lease_owner is None
    assert sent == ["resource_deferral"] and jobsvc.claim_next("w2") is None  # waits for available_at


def test_jitter_spreads_scheduled_starts(hosts):
    from backup_center.models import Source
    from backup_center.scheduler.service import Scheduler

    server(jitter_seconds=600)
    sch = Scheduler()
    sch.tick()
    with session_scope() as s:
        for sid in "abc":
            s.get(Source, sid).next_run_at = utcnow() - timedelta(minutes=2)
    r = sch.tick()
    with session_scope() as s:
        jobs = [s.get(Job, j) for j in r["enqueued"]]
        delays = [(j.available_at - utcnow()).total_seconds() for j in jobs if j.source_id in "abc"]
    assert len(delays) == 3 and all(-5 < d <= 600 for d in delays) and max(delays) - min(delays) > 0.01  # not all at the same instant
    assert select  # (import kept for readability of the queries above)

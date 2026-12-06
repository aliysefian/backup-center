from datetime import UTC, datetime, timedelta

import pytest
from conftest import login

from backup_center.core.db import session_scope
from backup_center.models import AlertState, Heartbeat, Job, Setting, Snapshot, Verification
from backup_center.models.base import utcnow
from backup_center.monitoring import notify
from backup_center.scheduler.service import Scheduler


def active(key):
    with session_scope() as s:
        a = s.get(AlertState, key)
        return bool(a and a.active)


def _job(s, source_id, n, state, warnings=None, minutes=0):
    s.add(Job(id=f"j{n}", source_id=source_id, kind="backup", trigger="scheduled", state=state, warnings=warnings or [], created_at=utcnow() - timedelta(minutes=minutes), finished_at=utcnow()))


def test_repeated_warnings_alert_raises_dedups_and_resolves(source):
    key = f"repeated_warnings:{source.id}"
    with session_scope() as s:
        for i in range(3):
            _job(s, source.id, i, "COMPLETED_WITH_WARNINGS", ["unfreeze hook failed"], minutes=30 - i)
    Scheduler().maintenance()
    Scheduler().maintenance()  # same condition again: still one alert, count grows but no duplicate row
    assert active(key)
    with session_scope() as s:
        assert s.query(AlertState).filter_by(dedup_key=key).count() == 1
        _job(s, source.id, 9, "COMPLETED", minutes=0)
    Scheduler().maintenance()
    assert not active(key)


def test_two_warnings_are_not_enough(source):
    with session_scope() as s:
        for i in range(2):
            _job(s, source.id, i, "COMPLETED_WITH_WARNINGS", ["w"], minutes=10 - i)
    Scheduler().maintenance()
    assert not active(f"repeated_warnings:{source.id}")


def _snap(s, source_id, n, expectations=None):
    s.add(Snapshot(source_id=source_id, job_id=f"s{n}", created_at=utcnow(), storage_mode="filesystem", verified_path=f"x/{n}", logical_size=1,
                   verification={"expectations": expectations} if expectations else {}))


def test_shrinking_backup_alert_follows_the_newest_snapshot(source):
    key = f"shrinking_backup:{source.id}"
    with session_scope() as s:
        _snap(s, source.id, 1, {"status": "suspect", "findings": [{"suspect": True, "message": "media: transferred 0 files"}]})
    Scheduler().maintenance()
    assert active(key)
    with session_scope() as s:
        s.query(Snapshot).update({"created_at": utcnow() - timedelta(days=1)})
        _snap(s, source.id, 2)  # a clean snapshot after it
    Scheduler().maintenance()
    assert not active(key)


@pytest.mark.parametrize(("kind", "event", "statuses"), [("repository_check", "repository_check_failed", ["failed", "failed"]), ("recovery_drill", "recovery_drill_failed", ["failed"])])
def test_verification_based_alerts(source, kind, event, statuses):
    key = f"{event}:{source.id}"
    with session_scope() as s:
        for i, st in enumerate(statuses):
            s.add(Verification(source_id=source.id, kind=kind, status=st, started_at=utcnow() - timedelta(hours=5 - i), finished_at=utcnow()))
    Scheduler().maintenance()
    assert active(key)
    with session_scope() as s:
        s.add(Verification(source_id=source.id, kind=kind, status="passed", started_at=utcnow(), finished_at=utcnow()))
    Scheduler().maintenance()
    assert not active(key)


def test_single_failed_repository_check_does_not_alert(source):
    with session_scope() as s:
        s.add(Verification(source_id=source.id, kind="repository_check", status="failed", started_at=utcnow()))
    Scheduler().maintenance()
    assert not active(f"repository_check_failed:{source.id}")


def _policy(**over):
    with session_scope() as s:
        s.add(Setting(key="notifications", value={"providers": {"webhook": {"enabled": True, "url": "https://hook.invalid/x"}}, **over}))


@pytest.fixture()
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(notify, "_dispatch", lambda pol, event, sev, title, body, sid: calls.append((event, sev, title)))
    return calls


def test_quiet_hours_hold_non_critical_alerts_until_the_period_ends(env, sent, monkeypatch):
    _policy(quiet_hours={"enabled": True, "start": "00:00", "end": "23:59", "timezone": "UTC"})
    assert notify.notify("backup_failed", "x failed", "b", dedup_key="k1") is False and sent == []
    assert active("k1")  # recorded for the dashboard even though nothing was sent
    assert notify.notify("checksum_mismatch", "corrupt", "b", dedup_key="k2") is True  # critical is never held back
    with session_scope() as s:
        s.get(Setting, "notifications").value = {"providers": {"webhook": {"enabled": True, "url": "https://hook.invalid/x"}}, "quiet_hours": {"enabled": False}}
    assert notify.notify("backup_failed", "x failed", "b", dedup_key="k1") is True  # delivered once the window is over


def test_quiet_window_wraps_midnight():
    pol = {"quiet_hours": {"enabled": True, "start": "22:00", "end": "07:00", "timezone": "UTC"}}
    at = lambda h: datetime(2026, 1, 1, h, 0, tzinfo=UTC)  # noqa: E731
    assert notify.in_quiet_hours(pol, at(23)) and notify.in_quiet_hours(pol, at(3)) and not notify.in_quiet_hours(pol, at(12))


def test_escalation_once_unless_acknowledged(env, sent):
    _policy(escalate_after_minutes=30, dedup_window_minutes=600)
    notify.notify("backup_failed", "Backup failed", "b", dedup_key="esc1")
    assert len(sent) == 1
    notify.notify("backup_failed", "Backup failed", "b", dedup_key="esc1")
    assert len(sent) == 1  # deduplicated while young
    with session_scope() as s:
        s.get(AlertState, "esc1").first_seen_at = utcnow() - timedelta(minutes=45)
    notify.notify("backup_failed", "Backup failed", "b", dedup_key="esc1")
    assert len(sent) == 2 and sent[1][2].startswith("ESCALATED")
    notify.notify("backup_failed", "Backup failed", "b", dedup_key="esc1")
    assert len(sent) == 2  # only once per incident
    # an acknowledged alert never escalates
    notify.notify("backup_failed", "Other", "b", dedup_key="esc2")
    with session_scope() as s:
        s.get(AlertState, "esc2").first_seen_at = utcnow() - timedelta(minutes=45)
    assert notify.acknowledge("esc2", "alice")
    n = len(sent)
    notify.notify("backup_failed", "Other", "b", dedup_key="esc2")
    assert len(sent) == n
    notify.resolve("esc2")
    assert notify.ack_info("esc2") is None  # a recurrence is a new incident


def test_incidents_api_gives_context_and_ack(client, source):
    admin = login(client, "admin")
    with session_scope() as s:
        s.add(Job(id="fail1", source_id=source.id, kind="backup", trigger="scheduled", state="FAILED", finished_at=utcnow(), stage_durations={"PREFLIGHT": 1.0, "FILE_TRANSFER": 3.0},
                  error={"code": "ssh_timeout", "message": "connect failed password=hunter2 token=abc"}))
        _snap(s, source.id, 5)
    notify.notify("missing_backup", "No verified backup", "b", source_id=source.id)
    inc = client.get("/api/v1/incidents", headers=admin).json()
    assert len(inc) == 1 and inc[0]["source_id"] == source.id
    assert inc[0]["failed_job"]["stage"] == "FILE_TRANSFER" and inc[0]["failed_job"]["error_code"] == "ssh_timeout"
    assert "hunter2" not in inc[0]["failed_job"]["message"]
    assert inc[0]["last_good_snapshot"] and inc[0]["next_check"] and inc[0]["acknowledged"] is None
    r = client.post("/api/v1/alerts/ack", json={"key": inc[0]["key"]}, headers=admin)
    assert r.status_code == 200
    assert client.get("/api/v1/incidents", headers=admin).json()[0]["acknowledged"]["by"] == "admin"
    assert client.post("/api/v1/alerts/ack", json={"key": "nope"}, headers=admin).status_code == 404
    assert client.post("/api/v1/alerts/ack", json={"key": inc[0]["key"]}, headers=login(client, "viewer")).status_code == 403


def test_notification_settings_validate_quiet_hours_and_escalation(client):
    admin = login(client, "admin")
    ok = client.put("/api/v1/notifications", json={"quiet_hours": {"enabled": True, "start": "23:00", "end": "06:30", "timezone": "Asia/Tehran"}, "escalate_after_minutes": 60}, headers=admin)
    assert ok.status_code == 200
    pol = client.get("/api/v1/notifications", headers=admin).json()["policy"]
    assert pol["quiet_hours"]["start"] == "23:00" and pol["escalate_after_minutes"] == 60
    assert client.put("/api/v1/notifications", json={"quiet_hours": {"start": "25:00"}}, headers=admin).status_code == 422
    assert client.put("/api/v1/notifications", json={"escalate_after_minutes": -1}, headers=admin).status_code == 422


def test_external_heartbeat_pings_only_when_components_are_alive(env, monkeypatch):
    import httpx

    from backup_center.core import config

    pings = []
    monkeypatch.setattr(httpx, "get", lambda url, **kw: pings.append(url) or type("R", (), {"raise_for_status": lambda self: None})())
    monkeypatch.setenv("BC_HEARTBEAT_URL", "https://hc.invalid/ping/secret-token")
    config.reset_settings_cache()
    sch = Scheduler()
    sch._external_heartbeat()
    assert pings == []  # nothing is running: the monitor must notice
    with session_scope() as s:
        s.add_all([Heartbeat(component="scheduler", at=utcnow()), Heartbeat(component="worker:w1", at=utcnow())])
    sch._external_heartbeat()
    assert pings == ["https://hc.invalid/ping/secret-token"]
    monkeypatch.setenv("BC_HEARTBEAT_URL", "http://insecure.invalid/x")
    config.reset_settings_cache()
    Scheduler()._external_heartbeat()
    assert len(pings) == 1  # plain http is refused

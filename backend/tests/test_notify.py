from backup_center.core.db import session_scope
from backup_center.models import AlertState, Setting
from backup_center.monitoring import notify


def _enable(on: bool) -> None:
    with session_scope() as s:
        s.merge(Setting(key="notifications", value={"providers": {"webhook": {"enabled": on, "url": "http://example.invalid"}}, "dedup_window_minutes": 60}))


def test_dedup_window_only_counts_real_notifications(env, monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(notify, "_dispatch", lambda pol, event, sev, title, body, sid: sent.append(event))
    _enable(False)
    assert notify.notify("backup_failed", "t", "b", source_id="s") is False  # nothing configured: recorded, not sent
    with session_scope() as s:
        a = s.get(AlertState, "backup_failed:s")
        assert a.active and a.notified_at is None and a.first_seen_at is not None
    _enable(True)
    assert notify.notify("backup_failed", "t", "b", source_id="s") is True  # ongoing problem still notifies
    assert notify.notify("backup_failed", "t", "b", source_id="s") is False  # de-duplicated inside the window
    assert notify.notify("backup_failed", "t", "b", source_id="other") is True  # different source: separate alert
    notify.resolve("backup_failed:s")
    assert notify.notify("backup_failed", "t", "b", source_id="s") is True  # recovered then failed again
    assert sent == ["backup_failed"] * 3


def test_event_policy_and_force(env, monkeypatch):
    sent: list[str] = []
    monkeypatch.setattr(notify, "_dispatch", lambda pol, event, sev, title, body, sid: sent.append(event))
    _enable(True)
    assert notify.notify("backup_success", "ok", "b", source_id="s") is False  # off by default
    assert notify.notify("checksum_mismatch", "bad", "b", source_id="s") is True
    assert notify.notify("checksum_mismatch", "bad", "b", source_id="s", force=True) is True
    assert sent == ["checksum_mismatch"] * 2

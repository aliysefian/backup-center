from datetime import UTC, datetime, timedelta

from conftest import login

from backup_center.core.db import session_scope
from backup_center.models import Snapshot, Verification
from backup_center.models.base import utcnow
from backup_center.services.objectives import daily_worst_age


def at(day, hour):
    return datetime(2026, 1, day, hour, tzinfo=UTC)


def test_worst_age_per_day():
    times = [at(1, 3), at(2, 3), at(2, 15), at(4, 3)]  # no backup on the 3rd
    rows = {r["date"]: r for r in daily_worst_age(times, at(2, 0), at(4, 12), "UTC")}
    assert rows["2026-01-02"]["worst_age_hours"] == 24.0 and rows["2026-01-02"]["snapshots"] == 2  # 03:00 the day before until 03:00 today
    assert rows["2026-01-03"]["worst_age_hours"] == 33.0  # newest was 15:00 on the 2nd; the gap runs to midnight and beyond the day's end
    assert rows["2026-01-04"]["snapshots"] == 1


def test_two_backups_a_day_lower_the_worst_age():
    times = [at(1, 3), at(1, 15), at(2, 3), at(2, 15), at(3, 3)]
    rows = daily_worst_age(times, at(2, 0), at(2, 23), "UTC")
    assert rows[0]["worst_age_hours"] == 12.0


def test_no_history_gives_unknown_not_a_pass():
    rows = daily_worst_age([], at(1, 0), at(2, 12), "UTC")
    assert all(r["worst_age_hours"] is None for r in rows)


def test_history_endpoint_reports_targets_and_restores(client, source):
    admin = login(client, "admin")
    now = utcnow()
    with session_scope() as s:
        for i in range(3):
            s.add(Snapshot(source_id=source.id, job_id=f"h{i}", created_at=now - timedelta(days=i, hours=1), storage_mode="filesystem", verified_path=f"x/{i}", logical_size=1))
        s.add(Verification(source_id=source.id, kind="restore_test", status="passed", started_at=now - timedelta(days=1), finished_at=now - timedelta(days=1), details={"results": [{"duration_s": 30.0}]}))
        s.add(Verification(source_id=source.id, kind="recovery_drill", status="failed", started_at=now - timedelta(hours=3), finished_at=now - timedelta(hours=3), details={"duration_s": None}))
    h = client.get(f"/api/v1/sources/{source.id}/objectives/history", params={"days": 7}, headers=admin).json()
    assert h["rpo_hours"] == 30 and len(h["daily"]) >= 7
    recent = [d for d in h["daily"] if d["worst_age_hours"] is not None]
    assert recent and all(d["met"] is True for d in recent[-2:])
    assert [(r["kind"], r["status"]) for r in h["restores"]] == [("restore_test", "passed"), ("recovery_drill", "failed")]
    assert h["restores"][0]["duration_seconds"] == 30.0 and h["restores"][0]["met"] is None  # no RTO target set
    assert client.get("/api/v1/sources/nope/objectives/history", headers=admin).status_code == 404

from datetime import UTC, datetime, timedelta

from backup_center.core.config import RetentionConfig
from backup_center.storage.retention import SnapRef, plan_retention

NOW = datetime(2026, 11, 27, 3, 0, tzinfo=UTC)


def daily(n, **kw):
    return [SnapRef(f"s{i}", NOW - timedelta(days=i), **kw) for i in range(n)]


def test_gfs_counts():
    snaps = daily(400)
    plan = plan_retention(snaps, RetentionConfig(daily=14, weekly=8, monthly=12, yearly=2), "Asia/Tehran")
    kept = set(plan.keep)
    assert {f"s{i}" for i in range(14)} <= kept
    assert 14 < len(kept) < 14 + 8 + 12 + 2 + 1
    assert set(plan.remove).isdisjoint(kept)
    assert len(plan.remove) + len(kept) == 400


def test_last_known_good_never_removed_even_with_zero_policy():
    plan = plan_retention(daily(5), RetentionConfig(daily=0, weekly=0, monthly=0, yearly=0), "UTC")
    assert plan.keep == {"s0": ["last known-good"]}
    assert len(plan.remove) == 4


def test_pinned_and_protected_preserved():
    snaps = daily(30)
    snaps[25].pinned = True
    plan = plan_retention(snaps, RetentionConfig(daily=3, weekly=0, monthly=0, yearly=0), "UTC", protect_ids={"s20"})
    assert "s25" in plan.keep and "s20" in plan.keep
    assert "s25" not in plan.remove and "s20" not in plan.remove


def test_failed_snapshots_do_not_count_as_good():
    snaps = daily(3)
    snaps[0].good = False  # unverified: must not become the "last known-good"
    plan = plan_retention(snaps, RetentionConfig(daily=1, weekly=0, monthly=0, yearly=0), "UTC")
    assert "s1" in plan.keep


def test_empty():
    assert plan_retention([], RetentionConfig(), "UTC").remove == []


def test_suspect_newest_never_displaces_clean_snapshots():
    from datetime import UTC, datetime, timedelta

    from backup_center.core.config import RetentionConfig
    from backup_center.storage.retention import SnapRef, plan_retention

    base = datetime(2026, 1, 10, 3, tzinfo=UTC)
    snaps = [SnapRef(f"s{i}", base - timedelta(days=i)) for i in range(1, 4)]  # three clean days
    snaps.append(SnapRef("bad", base, suspect=True))  # today's backup came back empty
    plan = plan_retention(snaps, RetentionConfig(daily=3, weekly=0, monthly=0, yearly=0), "UTC")
    assert plan.remove == []  # all three clean days survive; the suspect one is simply not counted
    assert "bad" not in plan.keep or "last known-good" not in plan.keep["bad"]
    assert "last known-good" in plan.keep["s1"]


def test_suspect_ages_out_once_a_clean_snapshot_follows():
    from datetime import UTC, datetime, timedelta

    from backup_center.core.config import RetentionConfig
    from backup_center.storage.retention import SnapRef, plan_retention

    base = datetime(2026, 1, 10, 3, tzinfo=UTC)
    snaps = [SnapRef("clean-new", base), SnapRef("bad", base - timedelta(days=1), suspect=True), SnapRef("clean-old", base - timedelta(days=2))]
    plan = plan_retention(snaps, RetentionConfig(daily=2, weekly=0, monthly=0, yearly=0), "UTC")
    assert plan.remove == ["bad"]
    assert plan.keep.keys() == {"clean-new", "clean-old"}


def test_hourly_keeps_intraday_snapshots_and_defaults_off():
    from datetime import UTC, datetime, timedelta

    from backup_center.core.config import RetentionConfig
    from backup_center.storage.retention import SnapRef, plan_retention

    base = datetime(2026, 1, 10, 22, 30, tzinfo=UTC)
    snaps = [SnapRef(f"h{i}", base - timedelta(hours=6 * i)) for i in range(4)]  # 22:30, 16:30, 10:30, 04:30 on the same day
    off = plan_retention(snaps, RetentionConfig(daily=1, weekly=0, monthly=0, yearly=0), "UTC")
    assert off.remove == ["h1", "h2", "h3"]  # today's behaviour: one per day
    on = plan_retention(snaps, RetentionConfig(hourly=24, daily=1, weekly=0, monthly=0, yearly=0), "UTC")
    assert on.remove == [] and "hourly #1" in on.keep["h0"]
    few = plan_retention(snaps, RetentionConfig(hourly=2, daily=1, weekly=0, monthly=0, yearly=0), "UTC")
    assert few.remove == ["h2", "h3"]  # newest two hourly buckets plus the daily winner


def test_retention_config_default_hourly_is_zero():
    from backup_center.core.config import RetentionConfig

    assert RetentionConfig().hourly == 0

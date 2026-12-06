"""Observed recovery objectives over time, computed from snapshots and restore results (nothing extra is stored)."""

from __future__ import annotations

from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo


def daily_worst_age(snapshot_times: list[datetime], first_day: datetime, now: datetime, tz: str) -> list[dict]:
    """For each local day from `first_day` to `now`: the oldest the newest backup ever was during that day (the day's worst RPO),
    in hours, and how many snapshots were taken. `snapshot_times` may include times before `first_day` (the starting point)."""
    zi = ZoneInfo(tz)
    times = sorted(t.astimezone(zi) for t in snapshot_times)
    now_l = now.astimezone(zi)
    day = first_day.astimezone(zi).date()
    out = []
    while day <= now_l.date():
        start = datetime.combine(day, time.min, tzinfo=zi)
        end = min(datetime.combine(day + timedelta(days=1), time.min, tzinfo=zi), now_l)
        cursor = max((t for t in times if t <= start), default=None)  # newest backup when the day began
        marks = [t for t in times if start < t < end]
        worst: float | None = None
        for t in [*marks, end]:
            if cursor is not None:
                age = (t - cursor).total_seconds() / 3600  # how old the newest backup is just before t
                worst = age if worst is None else max(worst, age)
            cursor = t if t in marks else cursor
        out.append({"date": day.isoformat(), "worst_age_hours": None if worst is None else round(worst, 2), "snapshots": len(marks)})
        day += timedelta(days=1)
    return out

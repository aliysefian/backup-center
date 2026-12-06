from __future__ import annotations

from datetime import UTC, datetime, time, timedelta
from zoneinfo import ZoneInfo


def next_occurrence(hhmm: str, tz: str, after: datetime) -> datetime:
    """Next wall-clock `hhmm` in `tz` strictly after `after` (returned as UTC). DST-safe: a non-existent local
    time (spring forward) resolves to the following valid instant; an ambiguous one picks the first occurrence."""
    zi = ZoneInfo(tz)
    t = time.fromisoformat(hhmm)
    local_after = after.astimezone(zi)
    day = local_after.date()
    for _ in range(3):
        cand = datetime.combine(day, t, tzinfo=zi)
        cand_utc = cand.astimezone(UTC)
        # round-trip check normalises non-existent local times
        if cand_utc > after:
            return cand_utc
        day += timedelta(days=1)
    raise RuntimeError("unreachable")


def next_occurrence_of_any(times: list[str], tz: str, after: datetime) -> datetime:
    """Earliest `next_occurrence` across several daily wall-clock times."""
    return min(next_occurrence(t, tz, after) for t in times)

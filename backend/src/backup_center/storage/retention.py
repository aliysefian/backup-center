"""Retention policy (GFS-style) with safety rules: last known-good and pinned snapshots are never removed."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from ..core.config import RetentionConfig


@dataclass
class SnapRef:
    id: str
    created_at: datetime
    pinned: bool = False
    size: int = 0
    good: bool = True  # verified (even with warnings)
    suspect: bool = False  # flagged by source expectations (empty / shrunken): never a basis for pruning older data


@dataclass
class Plan:
    keep: dict[str, list[str]] = field(default_factory=dict)  # snapshot id -> reasons
    remove: list[str] = field(default_factory=list)


def plan_retention(snaps: list[SnapRef], pol: RetentionConfig, tz: str, protect_ids: set[str] | None = None) -> Plan:
    zi = ZoneInfo(tz)
    ordered = sorted((s for s in snaps if s.good and not s.suspect), key=lambda s: s.created_at, reverse=True)
    plan = Plan()

    def keep(sid: str, why: str) -> None:
        plan.keep.setdefault(sid, []).append(why)

    def bucket(key_fn, limit: int, label: str) -> None:  # noqa: ANN001
        seen: set = set()
        for s in ordered:
            if len(seen) >= limit:
                return
            k = key_fn(s.created_at.astimezone(zi))
            if k not in seen:
                seen.add(k)
                keep(s.id, f"{label} #{len(seen)}")

    bucket(lambda t: (t.date(), t.hour), pol.hourly, "hourly")
    bucket(lambda t: t.date(), pol.daily, "daily")
    bucket(lambda t: t.isocalendar()[:2], pol.weekly, "weekly")
    bucket(lambda t: (t.year, t.month), pol.monthly, "monthly")
    bucket(lambda t: t.year, pol.yearly, "yearly")
    if ordered:
        keep(ordered[0].id, "last known-good")
    for s in snaps:
        if s.pinned:
            keep(s.id, "pinned")
        if protect_ids and s.id in protect_ids:
            keep(s.id, "protected (active job / export)")
    plan.remove = [s.id for s in ordered if s.id not in plan.keep]
    # A suspect snapshot is kept while it is newer than the newest clean one (it may be the only recent copy); once a clean
    # snapshot exists after it, it ages out like any other so a one-off flag cannot hold space forever.
    if ordered:
        newest_clean = ordered[0].created_at
        plan.remove += [s.id for s in snaps if s.good and s.suspect and s.created_at < newest_clean and s.id not in plan.keep]
    return plan

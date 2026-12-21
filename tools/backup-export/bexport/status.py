"""Sanitized status documents for Backup Center (it cannot ask: there is no command channel). Nothing secret, no paths, no raw errors."""

from __future__ import annotations

import shutil
from datetime import datetime
from typing import Any

from . import VERSION, perms, retention, state
from .config import Config
from .runner import PROVIDER_DIR, locate
from .util import iso, now, write_json


def _sources(cfg: Config) -> list[tuple[str, str, bool, Any]]:
    out = []
    for sid in cfg.source_ids():
        prov, src = locate(cfg, sid)
        out.append((sid, prov, bool(getattr(src, "enabled", True)), src.schedule))
    return out


def build(cfg: Config) -> dict[str, dict[str, Any]]:
    exports = retention.list_exports(cfg.export_dir)
    ret = retention.apply(cfg, dry_run=True)
    du = shutil.disk_usage(cfg.export_dir) if cfg.export_dir.is_dir() else None
    inv_sources, sched, health_sources = [], [], []
    for sid, prov, enabled, sch in _sources(cfg):
        mine = sorted((e for e in exports if e.source_id == sid), key=lambda e: e.export_id, reverse=True)
        rule = cfg.source_retention.get(sid, cfg.retention)
        inv_sources.append({"id": sid, "provider": prov, "directory": f"{PROVIDER_DIR[prov]}/{sid}", "enabled": enabled, "available_exports": len(mine),
                            "latest_export_id": mine[0].export_id if mine else None, "retention": {"minimum_age_hours": rule.minimum_age_hours, "keep_last_successful": rule.keep_last_successful}})  # fmt: skip
        sched.append({"id": sid, "on_calendar": sch.on_calendar, "expected_interval_hours": sch.expected_interval_hours, "jitter_seconds": sch.jitter_seconds})
        st = state.load(cfg.state_dir, sid)
        health_sources.append({"id": sid, "last_start": st.get("last_start"), "last_status": st.get("last_status"),
                               "last_success": (st.get("last_success") or {}).get("at"), "last_success_export_id": (st.get("last_success") or {}).get("export_id"),
                               "last_failure_at": (st.get("last_failure") or {}).get("at"), "last_failure_category": (st.get("last_failure") or {}).get("category")})  # fmt: skip
    t = iso(now())
    return {
        "inventory.json": {"schema_version": 1, "toolkit_version": VERSION, "server_id": cfg.server_id, "generated_at": t, "sources": inv_sources},
        "schedules.json": {"schema_version": 1, "server_id": cfg.server_id, "generated_at": t, "sources": sched},
        "health.json": {"schema_version": 1, "server_id": cfg.server_id, "generated_at": t, "sources": health_sources,
                        "storage": {"export_free_percent": round(du.free * 100 / du.total, 1) if du else None, "storage_pressure": ret["storage_pressure"], "protected_bytes": ret["protected_bytes"]}},
    }  # fmt: skip


def write(cfg: Config) -> None:
    d = cfg.export_dir / "status"
    d.mkdir(parents=True, exist_ok=True)
    perms.apply(d, is_dir=True)
    for name, doc in build(cfg).items():
        write_json(d / name, doc, 0o600)  # atomic: a reader never sees a half-written document
        perms.apply(d / name, is_dir=False)


__all__ = ["build", "datetime", "write"]

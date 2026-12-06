"""Retention preview/apply with audit. Snapshot expiration (forget) is separate from repository prune."""

from __future__ import annotations

import shutil
from collections.abc import Callable
from typing import Any

from sqlalchemy import select

from ..core.config import RetentionConfig, Settings, SourceConfig
from ..core.db import session_scope
from ..core.paths import is_within
from ..models import AuditLog, Job, ReplicationJob, Snapshot, Source, StorageRepository
from ..models.base import utcnow
from ..storage.layout import dir_size
from ..storage.restic import Restic
from ..storage.retention import SnapRef, plan_retention
from .snapshots import snapshot_dir


def _policy(src: Source) -> RetentionConfig:
    return SourceConfig.from_stored(src.config).retention


def _active_protect(s, source_id: str) -> set[str]:  # noqa: ANN001
    """Snapshots referenced by non-terminal export/verify jobs are protected."""
    from ..models import ACTIVE_STATES

    ids: set[str] = set()
    for j in s.scalars(select(Job).where(Job.source_id == source_id, Job.state.in_(ACTIVE_STATES), Job.kind.in_(("export", "verify", "restore_test")))):
        if sid := (j.params or {}).get("snapshot_id"):
            ids.add(sid)
    # Keep local data until every requested cloud copy completes. Failed jobs
    # stay protected so operators can retry them.
    ids.update(s.scalars(select(ReplicationJob.snapshot_id).join(Snapshot, Snapshot.id == ReplicationJob.snapshot_id).where(
        Snapshot.source_id == source_id, ReplicationJob.state.not_in(("COMPLETED", "CANCELLED")))))
    # Also guard the narrow window between local publication and queue creation,
    # including a transient failure to enqueue after the local backup succeeded.
    repositories = s.scalars(select(StorageRepository).where(StorageRepository.enabled.is_(True))).all()
    for snap in s.scalars(select(Snapshot).where(Snapshot.source_id == source_id, Snapshot.status != "expired")):
        for repository in repositories:
            if snap.created_at >= repository.created_at and (repository.assignments or {}).get(source_id) and not s.scalar(select(ReplicationJob.id).where(
                ReplicationJob.snapshot_id == snap.id, ReplicationJob.repository_id == repository.id)):
                ids.add(snap.id)
    return ids


def _offsite_copies(s, snapshot_ids: list[str]) -> dict[str, list[str]]:  # noqa: ANN001
    """snapshot id -> names of the repositories holding a completed (read-back verified) copy."""
    out: dict[str, list[str]] = {}
    if not snapshot_ids:
        return out
    rows = s.execute(select(ReplicationJob.snapshot_id, StorageRepository.name).join(StorageRepository, StorageRepository.id == ReplicationJob.repository_id).where(
        ReplicationJob.snapshot_id.in_(snapshot_ids), ReplicationJob.state == "COMPLETED"))
    for sid, name in rows:
        out.setdefault(sid, []).append(name)
    return out


def _preview_warnings(remove: list, copies: dict[str, list[str]]) -> list[str]:
    only = [x for x in remove if not copies.get(x.id)]
    if not only:
        return []
    return [f"{len(only)} of {len(remove)} snapshot(s) to be removed have no completed offsite copy: removing them destroys the only copy of those points in time."]


def preview(st: Settings, source_id: str) -> dict[str, Any]:
    with session_scope() as s:
        src = s.get(Source, source_id)
        if not src:
            raise LookupError(source_id)
        snaps = s.scalars(select(Snapshot).where(Snapshot.source_id == source_id, Snapshot.status != "expired")).all()
        in_flight = s.scalar(select(Job.id).where(Job.source_id == source_id, Job.kind == "backup", Job.state == "REPOSITORY_COMMIT"))
        plan = plan_retention(
            [SnapRef(x.id, x.created_at, x.pinned, x.logical_size, suspect=bool((x.verification or {}).get("expectations", {}).get("status") == "suspect")) for x in snaps], _policy(src), st.timezone, _active_protect(s, source_id)
        )  # fmt: skip
        by_id = {x.id: x for x in snaps}
        remove = [by_id[i] for i in plan.remove]
        copies = _offsite_copies(s, [x.id for x in snaps])
        phys = 0
        if st.storage_mode == "filesystem":
            for x in remove:
                p = snapshot_dir(st, x)
                if p.exists():
                    phys += dir_size(p).physical
        return {
            "source_id": source_id,
            "policy": _policy(src).model_dump(),
            "suspect_snapshots": [x.id for x in snaps if (x.verification or {}).get("expectations", {}).get("status") == "suspect"],
            "blocked": bool(in_flight),
            "blocked_reason": "a backup commit is in progress" if in_flight else None,
            "keep": [{"id": i, "created_at": by_id[i].created_at.isoformat(), "reasons": r, "offsite": copies.get(i, [])} for i, r in plan.keep.items() if i in by_id],
            "remove": [{"id": x.id, "created_at": x.created_at.isoformat(), "logical_size": x.logical_size, "offsite": copies.get(x.id, []), "only_copy": not copies.get(x.id)} for x in remove],
            "warnings": _preview_warnings(remove, copies),
            "reclaim_logical_bytes": sum(x.logical_size for x in remove),
            "reclaim_physical_estimate_bytes": phys if st.storage_mode == "filesystem" else None,
            "note": (
                "Exact reclaimed space for restic repositories is only known after pruning: deduplicated data shared with kept snapshots "
                "is not freed." if st.storage_mode == "restic" else "Estimate counts hard-linked data that is not shared with kept snapshots only once."
            ),
        }  # fmt: skip


def apply_retention(st: Settings, source_id: str, *, actor: str, prune: bool = True, log: Callable[[str, str], None] = lambda lvl, m: None) -> dict[str, Any]:
    pv = preview(st, source_id)
    if pv["blocked"]:
        raise RuntimeError(pv["blocked_reason"])
    ids = [r["id"] for r in pv["remove"]]
    details = {r["id"]: r for r in pv["remove"]}
    removed: list[str] = []
    restic_removed = False
    for sid in ids:
        with session_scope() as s:
            sn = s.get(Snapshot, sid)
            if not sn or sn.pinned:
                continue
            path = snapshot_dir(st, sn)
            if not is_within(st.verified_dir, path):
                raise RuntimeError(f"refusing to delete outside verified dir: {path}")
            restic_id = sn.restic_snapshot_id
            mode = sn.storage_mode
        try:
            if mode == "restic" and restic_id:
                Restic(st.repositories_dir / source_id, st).forget([restic_id])
            if path.exists():
                shutil.rmtree(path)
        except Exception as e:  # noqa: BLE001
            # retention failure must never harm remaining snapshots: stop and report
            log("ERROR", f"retention aborted at {sid}: {e}")
            raise
        with session_scope() as s:
            sn = s.get(Snapshot, sid)
            if sn:
                sn.status, sn.expired_at = "expired", utcnow()
            s.add(AuditLog(actor=actor, action="retention.delete", target=sid, detail={"source": source_id, "restic": restic_id}))
        removed.append(sid)
        restic_removed = restic_removed or mode == "restic"
        log("INFO", f"expired snapshot {sid}")
    pruned = False
    if prune and removed and restic_removed:
        Restic(st.repositories_dir / source_id, st).prune()
        pruned = True
        log("INFO", "repository pruned")
    return {
        "removed": removed, "pruned": pruned, "kept": len(pv["keep"]), "maintenance": True,
        "removed_details": [{"id": i, "created_at": details[i]["created_at"], "logical_size": details[i]["logical_size"], "only_copy": details[i]["only_copy"]} for i in removed],
        "reclaimed_logical_bytes": sum(details[i]["logical_size"] for i in removed), "preceding_backup": _preceding_backup(source_id),
        "suspect_snapshots": pv.get("suspect_snapshots", []),
    }


def _preceding_backup(source_id: str) -> dict[str, Any] | None:
    """The newest successful backup before this maintenance run: retention itself never creates a snapshot."""
    with session_scope() as s:
        j = s.scalars(select(Job).where(Job.source_id == source_id, Job.kind == "backup", Job.state.in_(("COMPLETED", "COMPLETED_WITH_WARNINGS"))).order_by(Job.finished_at.desc())).first()
        return {"job_id": j.id, "finished_at": j.finished_at.isoformat() if j.finished_at else None, "trigger": j.trigger, "snapshot_id": j.snapshot_id, "state": j.state} if j else None

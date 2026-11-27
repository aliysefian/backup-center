"""Non-backup job kinds. They share the queue, leases, events and cancellation of backup jobs."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from sqlalchemy import select

from ..backup.pipeline import GUARANTEES, IntegrityFailure, PermanentFailure  # noqa: F401
from ..backup.preflight import local_checks, source_checks
from ..core.db import session_scope
from ..core.paths import safe_join
from ..models import Job, RecoveryRequest, Snapshot, SnapshotFile, Verification
from ..models.base import utcnow
from ..providers.postgresql.local import list_archive
from ..providers.ssh.client import SSHClient
from ..recovery.restore_test import run_restore_test
from ..services import snapshots as snapsvc
from ..storage.restic import Restic
from ..verification.checksums import sha256_file
from .context import JobContext


def run_connection_test(ctx: JobContext) -> str:
    ctx.set_state("PREFLIGHT")
    ssh = SSHClient(ctx.cfg.ssh, should_cancel=ctx.should_cancel)
    checks = [c.as_dict() for c in local_checks(ctx.settings, restore=True) + source_checks(ctx.cfg, ssh)]
    for c in checks:
        ctx.log("INFO" if c["ok"] else "ERROR", f"{c['name']}: {c['detail']}")
    ok = all(c["ok"] or c["severity"] == "warning" for c in checks)
    ctx.put(result={"checks": checks, "ok": ok})
    with session_scope() as s:
        from ..models import Source

        src = s.get(Source, ctx.cfg.id)
        if src:
            src.health = "ok" if ok else ("unreachable" if any(c["name"].startswith("ssh") and not c["ok"] for c in checks) else "degraded")
            src.health_detail = {"checks": checks}
            src.health_checked_at = utcnow()
    if not ok:
        raise PermanentFailure("connection test failed: " + "; ".join(f"{c['name']}: {c['detail']}" for c in checks if not c["ok"] and c["severity"] == "error"), "connection_test")
    return "COMPLETED"


def _snapshot(job: Job) -> Snapshot:
    with session_scope() as s:
        snap = s.get(Snapshot, job.params["snapshot_id"])
        if not snap:
            raise PermanentFailure("snapshot not found", "not_found")
        s.expunge(snap)
        return snap


def verify_snapshot_files(ctx: JobContext, snap: Snapshot, base: Path) -> dict:
    """Recompute SHA-256 of every file of the snapshot against the signed manifest."""
    st = ctx.settings
    manifest, sig_ok = snapsvc.load_manifest(st, snap)
    bad, missing, ok_n = [], [], 0
    for f in manifest["files"]:
        ctx.check_cancel()
        try:
            p = safe_join(base, f["path"])
        except ValueError:
            bad.append(f["path"])
            continue
        if not p.is_file():
            missing.append(f["path"])
            continue
        if p.stat().st_size != f["size_bytes"] or sha256_file(p, should_cancel=ctx.should_cancel) != f["destination_sha256"]:
            bad.append(f["path"])
        else:
            ok_n += 1
    return {"manifest_signature_valid": sig_ok, "files_ok": ok_n, "files_corrupt": bad[:200], "files_missing": missing[:200],
            "passed": sig_ok and not bad and not missing}  # fmt: skip


def run_verify(ctx: JobContext) -> str:
    ctx.set_state("CHECKSUM_VERIFICATION")
    with session_scope() as s:
        job = s.get(Job, ctx.job_id)
        assert job
        params = dict(job.params)
    snap = _snapshot(Job(params=params))
    v = Verification(snapshot_id=snap.id, source_id=snap.source_id, job_id=ctx.job_id, kind="snapshot_sha256", status="pending")
    with session_scope() as s:
        s.add(v)
    ctx.log("INFO", f"verifying snapshot {snap.id} ({snap.storage_mode})")
    with snapsvc.materialize(ctx.settings, snap, None, ctx.should_cancel) as base:
        res = verify_snapshot_files(ctx, snap, base)
    status = "passed" if res["passed"] else "failed"
    with session_scope() as s:
        row = s.get(Verification, v.id)
        assert row
        row.status, row.details, row.finished_at = status, res, utcnow()
        sn = s.get(Snapshot, snap.id)
        if sn:
            sn.verification = {**sn.verification, "last_reverified_at": utcnow().isoformat(), "last_reverify_status": status}
    ctx.put(result=res, integrity_status=status)
    if status == "failed":
        raise IntegrityFailure(f"snapshot verification failed: {res}", "snapshot_corrupt")
    return "COMPLETED"


def run_restore_test_job(ctx: JobContext) -> str:
    ctx.set_state("RESTORE_TEST")
    with session_scope() as s:
        job = s.get(Job, ctx.job_id)
        assert job
        params = dict(job.params)
    snap = _snapshot(Job(params=params))
    dbs = {d.name: d for d in ctx.cfg.enabled_databases()}
    results, failures = [], []
    wanted = [w.rstrip("/") for w in params.get("resources") or []]
    with snapsvc.materialize(ctx.settings, snap, ["databases"] + [d.name for d in ctx.cfg.directories if any(r.directory == d.name for db in ctx.cfg.enabled_databases() for r in db.media_references)], ctx.should_cancel) as base:
        manifest, sig_ok = snapsvc.load_manifest(ctx.settings, snap)
        if not sig_ok:
            raise IntegrityFailure("manifest signature invalid", "manifest_tampered")
        media = {d.name: base / d.name for d in ctx.cfg.directories}
        for f in manifest["files"]:
            if f["path"].startswith("databases/") and f["path"].endswith(".dump"):
                if wanted and not any(f["path"] == w or f["path"].startswith(w + "/") or w == "databases" for w in wanted):
                    continue
                name = f["path"].split("/", 1)[1][:-5]
                dump = base / f["path"]
                if sha256_file(dump) != f["destination_sha256"]:
                    failures.append(f"{name}: checksum mismatch")
                    continue
                dbcfg = dbs.get(name)
                if dbcfg is None:
                    from ..core.config import DatabaseConfig

                    dbcfg = DatabaseConfig(name=name)
                try:
                    meta = list_archive(dump)
                    results.append(run_restore_test(ctx.settings, ctx.job_id, dbcfg, dump, meta, media, should_cancel=ctx.should_cancel, log=ctx.log))
                except Exception as e:  # noqa: BLE001
                    results.append(getattr(e, "result", {"database": name, "status": "failed", "error": str(e)}))
                    failures.append(f"{name}: {e}")
    status = "failed" if failures else "passed"
    with session_scope() as s:
        s.add(Verification(snapshot_id=snap.id, source_id=snap.source_id, job_id=ctx.job_id, kind="restore_test", status=status, finished_at=utcnow(), details={"results": results}))
        sn = s.get(Snapshot, snap.id)
        if sn:
            sn.verification = {**sn.verification, "last_restore_test_at": utcnow().isoformat(), "last_restore_test_status": status}
    ctx.put(result={"results": results}, restore_status=status)
    if params.get("request_id"):
        with session_scope() as s:
            r = s.get(RecoveryRequest, params["request_id"])
            if r:
                r.status, r.finished_at, r.report = ("failed" if failures else "completed"), utcnow(), {"restore_test": results, "failures": failures}
    if not results and not failures:
        raise PermanentFailure("no database dumps matched the requested resources", "empty_selection")
    if failures:
        raise IntegrityFailure("restore test failed: " + " | ".join(failures), "restore_failed")
    return "COMPLETED"


def run_repository_check(ctx: JobContext) -> str:
    ctx.set_state("ARCHIVE_VERIFICATION")
    with session_scope() as s:
        job = s.get(Job, ctx.job_id)
        assert job
        level = job.params.get("level", "metadata")
        subset = str(job.params.get("subset", "10%"))
    st = ctx.settings
    v = Verification(source_id=ctx.cfg.id, job_id=ctx.job_id, kind="repository_check", level=level, status="pending")
    with session_scope() as s:
        s.add(v)
    if st.storage_mode == "restic":
        repo = Restic(st.repositories_dir / ctx.cfg.id, st)
        if not repo.exists():
            with session_scope() as s:
                any_snap = s.scalar(select(Snapshot.id).where(Snapshot.source_id == ctx.cfg.id, Snapshot.status != "expired", Snapshot.storage_mode == "restic"))
            if any_snap:
                raise IntegrityFailure("the repository is missing although snapshots reference it", "repository_corruption")
            with session_scope() as s:
                row = s.get(Verification, v.id)
                assert row
                row.status, row.details, row.finished_at = "not_tested", {"level": level, "note": "no snapshots yet: nothing to check"}, utcnow()
            ctx.put(result={"skipped": "no snapshots yet"})
            return "COMPLETED"
        res = repo.check(level, subset, ctx.should_cancel)
        ok = res.ok
        details = {"level": level, "exit": res.returncode, "output": res.tail(3000), "scope": {"metadata": "repository structure + index only", "sampled": "structure + sampled pack data", "full": "structure + ALL pack data"}[level]}
        with session_scope() as s:
            snaps = s.scalars(select(Snapshot).where(Snapshot.source_id == ctx.cfg.id, Snapshot.status != "expired")).all()
            have = {x["id"] for x in repo.snapshots()}
            missing = [x.id for x in snaps if x.restic_snapshot_id and x.restic_snapshot_id not in have]
        details["snapshots_missing_from_repository"] = missing
        ok = ok and not missing
    else:
        # filesystem mode: the only meaningful repository check is a full content hash of every snapshot
        bad = []
        with session_scope() as s:
            snaps = s.scalars(select(Snapshot).where(Snapshot.source_id == ctx.cfg.id, Snapshot.status != "expired")).all()
            for sn in snaps:
                s.expunge(sn)
        for sn in snaps:
            with snapsvc.materialize(st, sn) as base:
                r = verify_snapshot_files(ctx, sn, base)
            if not r["passed"]:
                bad.append({"snapshot": sn.id, **r})
        ok = not bad
        details = {"level": "full", "scope": "SHA-256 of every file of every snapshot", "failures": bad}
        level = "full"
    with session_scope() as s:
        row = s.get(Verification, v.id)
        assert row
        row.status, row.level, row.details, row.finished_at = ("passed" if ok else "failed"), level, details, utcnow()
    ctx.put(result=details, integrity_status="passed" if ok else "failed")
    if not ok:
        raise IntegrityFailure(f"repository check ({level}) failed: {str(details)[:500]}", "repository_corruption")
    return "COMPLETED"


def run_export(ctx: JobContext) -> str:
    ctx.set_state("REPOSITORY_COMMIT")
    st = ctx.settings
    with session_scope() as s:
        job = s.get(Job, ctx.job_id)
        assert job
        params = dict(job.params)
    snap = _snapshot(Job(params=params))
    req_id = params["request_id"]
    wanted: list[str] = params.get("resources") or [""]
    dest = st.recovery_dir / req_id
    dest.mkdir(parents=True, exist_ok=True, mode=0o700)
    with session_scope() as s:
        files = s.scalars(select(SnapshotFile).where(SnapshotFile.snapshot_id == snap.id)).all()
        for f in files:
            s.expunge(f)
    sel = [f for f in files if any(w == "" or f.path == w.rstrip("/") or f.path.startswith(w.rstrip("/") + "/") for w in wanted)]
    if not sel:
        raise PermanentFailure("no files match the requested resources", "empty_selection")
    copied, bad = 0, []
    include = sorted({w.rstrip("/") for w in wanted if w}) or None
    with snapsvc.materialize(st, snap, include, ctx.should_cancel) as base:
        for f in sel:
            ctx.check_cancel()
            src = safe_join(base, f.path)
            tgt = dest / f.path
            tgt.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, tgt)
            if f.sha256 and sha256_file(tgt) != f.sha256:
                bad.append(f.path)
            copied += 1
    report = {"request_id": req_id, "snapshot_id": snap.id, "files": copied, "corrupt": bad, "destination": str(dest), "at": utcnow().isoformat()}
    (dest / "RECOVERY-REPORT.json").write_text(json.dumps(report, indent=1))
    with session_scope() as s:
        r = s.get(RecoveryRequest, req_id)
        if r:
            r.status, r.report, r.finished_at, r.destination = ("failed" if bad else "completed"), report, utcnow(), str(dest)
    if bad:
        raise IntegrityFailure(f"exported files failed verification: {bad[:5]}", "export_corrupt")
    ctx.put(result=report)
    return "COMPLETED"


def run_retention(ctx: JobContext) -> str:
    from ..services.retention import apply_retention

    ctx.set_state("REPOSITORY_COMMIT")
    with session_scope() as s:
        job = s.get(Job, ctx.job_id)
        assert job
        apply_prune = bool(job.params.get("prune", True))
        actor = job.requested_by or "scheduler"
    result = apply_retention(ctx.settings, ctx.cfg.id, actor=actor, prune=apply_prune, log=ctx.log)
    ctx.put(result=result)
    return "COMPLETED"


KINDS = {
    "connection_test": run_connection_test,
    "verify": run_verify,
    "restore_test": run_restore_test_job,
    "repository_check": run_repository_check,
    "export": run_export,
    "retention": run_retention,
}

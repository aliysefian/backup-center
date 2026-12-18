"""Generic orchestration of an application-aware backup: durable stages, resumable transfer, verification and the commit into the
existing storage (restic / signed manifest / retention / offsite replication).

Stages (persisted in `application_executions.stages`; the UI timeline renders exactly these):
preflight -> lock -> generate -> artifacts -> config -> transfer -> verify -> commit -> cleanup

A job retry, a worker restart or a lost SSH connection re-enters this function with the same job id and therefore the same
execution: completed stages are validated and reused, so the application backup is generated once.
"""

from __future__ import annotations

import shutil
import time
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from ...backup import pipeline
from ...backup.pipeline import IntegrityFailure, PermanentFailure, Run, TransientFailure
from ...backup.preflight import local_checks
from ...core.db import session_scope
from ...core.logging import redact
from ...models import AuditLog, Job, Snapshot
from ...storage.layout import verified_rel_path
from ...verification.checksums import sha256_file
from ...worker.context import JobCancelled, JobContext
from ..proc import Cancelled, CommandError
from ..rsync import runner as rsync
from ..ssh import ops as sshops
from ..ssh.client import SSHClient, ssh_failure_kind
from .base import ApplicationBackupProvider, ConsistencyClass, ProviderContext, RemoteArtifact, VerificationClass, blocking
from .registry import get_provider
from .stages import COMPLETED, ExecutionStore, StageRunner, TransientStageError

GUARANTEE_NATIVE = (
    "Application-native backup: the application's own backup tool generated this archive while the application kept running. It is NOT an atomic "
    "snapshot across the application's components (database, repositories, uploads, ...). Configuration and secrets were captured separately; the "
    "external dependencies listed in this manifest are not included. A matching checksum proves transfer integrity, not application consistency "
    "or restorability; restore verification is reported separately."
)
GUARANTEE_QUIESCED = (
    "Application-native backup taken in an administrator-configured maintenance mode (application writers stopped for the generation window and "
    "restored afterwards). Still not an atomic snapshot of external dependencies; restore verification is reported separately."
)
SUBDIR = "gitlab"


class ChecksumMismatch(TransientStageError):
    code = "checksum_mismatch"


def _resource_kind(a: RemoteArtifact) -> str:
    return "application" if a.kind == "application_archive" else "appconfig"


def execute_application_backup(ctx: JobContext) -> str:
    """Returns COMPLETED | COMPLETED_WITH_WARNINGS. Raises the same failure types as the classic pipeline."""
    cfg, st = ctx.cfg, ctx.settings
    app = cfg.application
    assert app is not None
    provider = get_provider(app.type)
    ssh = SSHClient(cfg.ssh, should_cancel=ctx.should_cancel)
    execution_id = ctx.job_id
    job_dir = st.staging_dir / cfg.id / ctx.job_id
    remote_dir = sshops.remote_job_dir(cfg.ssh.remote_tmp_dir, ctx.job_id)
    store = ExecutionStore(execution_id, ctx.job_id, cfg.id, app.type)
    store.load_or_create()
    pctx = ProviderContext(job=ctx, cfg=cfg, app=app, ssh=ssh, store=store, settings=st, execution_id=execution_id, job_dir=job_dir, remote_dir=remote_dir)
    runner = StageRunner(ctx, store, attempts=app.stage_retry_attempts, base_delay=app.stage_retry_base_seconds)
    run = Run(ctx=ctx, ssh=ssh, job_dir=job_dir, mirror_root=st.staging_dir / cfg.id / "_mirror", remote_dir=remote_dir, password=None)
    job_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    if not store.get()["info"].get("start_notified"):
        store.merge("info", start_notified=True)
        _notify(ctx, "app_backup_started", "GitLab backup started", f"execution {execution_id}")
    final: str | None = None
    try:
        existing = _existing_snapshot_state(ctx.job_id)
        if existing:  # published by an earlier attempt that died before finishing the job
            ctx.log("INFO", "snapshot of this execution already exists: finishing")
            final = existing
        else:
            if not _published(ctx):
                _stages_until_verify(ctx, provider, runner, pctx, store)
            final = _commit(ctx, provider, runner, pctx, store, run)
        _cleanup(ctx, provider, runner, pctx, store)
        return final
    except BaseException as e:
        _on_failure(ctx, provider, pctx, store, e)
        raise


def _hook(ctx: JobContext, pctx: ProviderContext, store: ExecutionStore, event: str) -> None:
    """Run the administrator's hooks of one lifecycle event, once per execution (a resumed run does not repeat them)."""
    hooks = pctx.app.hooks.get(event) or []
    done = list(store.get()["info"].get("hooks_done") or [])
    for h in hooks:
        key = f"{event}/{h.name}"
        if key in done:
            continue
        ctx.log("INFO", f"hook {key}: running {h.argv[0]} (limit {h.timeout_seconds}s)")
        t0 = time.monotonic()
        try:
            res = pctx.ssh.exec(h.argv, timeout=h.timeout_seconds, check=False)
            ok, code, tail = res.ok, res.returncode, res.tail(400)
            transient = res.timed_out or res.returncode == 255
        except CommandError as e:
            ok, code, tail, transient = False, -1, str(e)[:400], bool(e.transient)
        tail = redact(tail)
        dur = round(time.monotonic() - t0, 1)
        with session_scope() as s:
            s.add(AuditLog(actor="system", action="hook.execute", target=f"{ctx.cfg.id}:{key}", detail={"job": ctx.job_id, "exit_code": code, "ok": ok, "duration_s": dur}))
        ctx.log("INFO" if ok else "ERROR", f"hook {key}: exit {code} in {dur}s" + ("" if ok else f": {tail}"))
        if ok:
            done.append(key)
            store.merge("info", hooks_done=done)
            continue
        if h.on_failure == "fail" and event not in ("on_failure", "on_cancel", "after_storage"):
            if transient:
                raise TransientStageError(f"hook {key} could not complete (connection or timeout): {tail}")
            raise PermanentFailure(f"hook {key} failed (exit {code}): {tail}", "hook_failed")
        ctx.warn(f"hook {key} failed (exit {code}) and its policy is to continue")
        done.append(key)
        store.merge("info", hooks_done=done)


def _published(ctx: JobContext) -> bool:
    st = ctx.settings
    return (st.verified_dir / verified_rel_path(ctx.cfg.id, ctx.started_at(), ctx.job_id, st.timezone)).exists()


def _existing_snapshot_state(job_id: str) -> str | None:
    with session_scope() as s:
        snap = s.scalar(select(Snapshot).where(Snapshot.job_id == job_id))
        if snap is None:
            return None
        return "COMPLETED" if snap.status == "verified" else "COMPLETED_WITH_WARNINGS"


# --------------------------------------------------------------------------------------------------- stages
def _stages_until_verify(ctx: JobContext, provider: ApplicationBackupProvider, runner: StageRunner, pctx: ProviderContext, store: ExecutionStore) -> None:
    resuming = store.stage("generate").get("status") == COMPLETED

    def reuse(stage: str):  # noqa: ANN202
        return lambda rec: provider.validate_reuse(pctx, stage, rec)

    # 1 preflight: always re-run (cheap); after generation only the checks that still matter are made
    runner.run("preflight", lambda: _preflight(ctx, provider, pctx, resuming), job_state="PREFLIGHT")
    # 2 lock: per-source exclusivity is the job queue's unique index; the remote flock is taken by the detached wrapper itself
    runner.run("lock", lambda: provider.prepare(pctx), job_state="SOURCE_PREPARATION")
    _hook(ctx, pctx, store, "before_backup")
    # 3 generate (reconciling: never starts a second generation for this execution)
    runner.run("generate", lambda: provider.create_backup(pctx), reuse=reuse("generate"), job_state="SOURCE_PREPARATION")
    _hook(ctx, pctx, store, "after_generation")

    # 4 artifacts: exactly the archive named after this execution
    def artifacts() -> dict[str, Any]:
        arts = provider.discover_artifacts(pctx)
        keep = [a for a in store.get()["artifacts"] if a["kind"] != "application_archive"]
        store.set_artifacts(keep + [a.as_dict() for a in arts])
        return {"artifacts": [a.name for a in arts], "size": sum(a.size for a in arts)}

    runner.run("artifacts", artifacts, reuse=reuse("artifacts"))

    # 5 configuration and secrets
    def config() -> dict[str, Any]:
        arts = provider.capture_configuration(pctx)
        keep = [a for a in store.get()["artifacts"] if a["kind"] == "application_archive"]
        store.set_artifacts(keep + [a.as_dict() for a in arts])
        try:
            inv = provider.recovery_inventory(pctx)
        except CommandError as e:
            inv = {}
            ctx.log("INFO", f"inventory after the backup not available: {str(e)[:120]}")
        if inv:
            store.merge("info", inventory_after=inv)
        else:
            ctx.warn("row counts of the live GitLab could not be read: a later restore verification can only check that the restore succeeds, not the amount of restored data")
        return {"artifacts": [a.name for a in arts]}

    runner.run("config", config, reuse=reuse("config"))
    arts = [RemoteArtifact.from_dict(a) for a in store.get()["artifacts"]]
    for a in arts:
        ctx.declare_resource(_resource_kind(a), a.name, a.kind == "application_archive")
        ctx.update_resource(_resource_kind(a), a.name, bytes_total=a.size, details={"source_sha256": a.sha256, "sensitive": bool(a.meta.get("sensitive"))})
    _hook(ctx, pctx, store, "before_transfer")
    # 6 transfer (resumable; per-artifact checkpoint)
    if store.stage("transfer").get("status") == "failed":
        _notify(ctx, "app_transfer_resumed", "GitLab backup transfer resumed", "the transfer continues from the artifacts already generated; no new backup is generated")
    try:
        runner.run("transfer", lambda: _transfer(ctx, pctx, store, arts), job_state="FILE_TRANSFER", attempts=pctx.app.stage_retry_attempts)
    except TransientFailure as e:
        _notify(ctx, "app_transfer_interrupted", "GitLab backup transfer interrupted", f"{e}. The generated backup is kept and the transfer is retried without generating a new one.")
        raise
    # 7 verify
    runner.run("verify", lambda: _verify(ctx, provider, pctx, store, arts), job_state="ARCHIVE_VERIFICATION", retry=False, reuse=lambda r: False)
    _hook(ctx, pctx, store, "after_verification")


def _preflight(ctx: JobContext, provider: ApplicationBackupProvider, pctx: ProviderContext, resuming: bool) -> dict[str, Any]:
    from ...backup.preflight import blocking as local_blocking

    last = _last_size(ctx.cfg.id)
    local = local_checks(ctx.settings, need_bytes=int(last * 1.25), restore=False)
    for c in local:
        ctx.log("INFO" if c.ok else "ERROR", f"preflight {c.name}: {c.detail}")
    if bad := local_blocking(local):
        raise PermanentFailure("; ".join(f"{c.name}: {c.detail}" for c in bad), "preflight_local")
    try:
        pctx.ssh.check_connection()
    except CommandError as e:
        kind = ssh_failure_kind(str(e))
        if kind == "network" or e.transient:
            raise TransientStageError(f"production server unreachable: {e}") from e
        raise PermanentFailure(str(e), "ssh_" + kind) from e
    checks = provider.preflight(pctx.ssh, ctx.cfg, ctx.settings, own_name=_own_name(pctx), resuming=resuming)
    for c in checks:
        ctx.log("INFO" if c.ok else ("ERROR" if c.severity == "error" else "WARNING"), f"preflight {c.name}: {c.detail}")
        if not c.ok and c.severity == "warning":
            ctx.warn(f"preflight {c.name}: {c.detail}")
    if bad := blocking(checks):
        raise PermanentFailure("; ".join(f"{c.name}: {c.detail}" for c in bad), "preflight_source")
    return {"checks": [c.as_dict() for c in checks], "resuming": resuming}


def _own_name(pctx: ProviderContext) -> str:
    from .gitlab.remote import backup_name

    return backup_name(pctx.execution_id)


def _last_size(source_id: str) -> int:
    with session_scope() as s:
        return int(s.scalar(select(Snapshot.logical_size).where(Snapshot.source_id == source_id).order_by(Snapshot.created_at.desc())) or 0)


def _transfer(ctx: JobContext, pctx: ProviderContext, store: ExecutionStore, arts: list[RemoteArtifact]) -> dict[str, Any]:
    dest = pctx.job_dir / SUBDIR
    dest.mkdir(parents=True, exist_ok=True)
    done: dict[str, Any] = dict((store.stage("transfer").get("detail") or {}).get("files") or {})
    app = pctx.app
    for a in arts:
        ctx.check_cancel()
        kind = _resource_kind(a)
        local = dest / a.name
        rec = done.get(a.name)
        if rec and rec.get("sha256") == a.sha256 and local.is_file() and local.stat().st_size == a.size:
            ctx.log("INFO", f"{a.name}: already transferred and verified by an earlier attempt, reused")
            ctx.progress(kind, a.name, a.size, a.size, None, force=True)
            continue
        ctx.update_resource(kind, a.name, status="running", bytes_total=a.size)

        def prog(done_b: int, _t: int | None, speed: float | None, a: RemoteArtifact = a, kind: str = kind) -> None:
            ctx.progress(kind, a.name, min(done_b, a.size), a.size, speed)

        # a partial file from an interrupted attempt is continued by rsync (--partial-dir inside dest), not restarted
        rsync.pull_files(pctx.cfg.ssh, a.remote_dir, [a.remote_name], dest, should_cancel=ctx.should_cancel, on_progress=prog, total=a.size, timeout=app.transfer_timeout_seconds)
        if a.remote_name != a.name:
            (dest / a.remote_name).replace(local)
        if not local.is_file() or local.stat().st_size != a.size:
            raise ChecksumMismatch(f"{a.name}: size after transfer differs from the source ({local.stat().st_size if local.exists() else 'missing'} vs {a.size})")
        sha = sha256_file(local, should_cancel=ctx.should_cancel)
        ok = sha == a.sha256
        ctx.update_resource(kind, a.name, transfer="passed", sha256="passed" if ok else "failed", status="done" if ok else "failed", bytes_done=a.size, details={"destination_sha256": sha})
        ctx.log("INFO" if ok else "ERROR", f"{a.name}: SHA-256 source {a.sha256[:16]} destination {sha[:16]} -> {'OK' if ok else 'MISMATCH'}")
        if not ok:
            local.unlink(missing_ok=True)
            shutil.rmtree(dest / ".rsync-partial", ignore_errors=True)
            n = int(store.stage("transfer").get("mismatches", 0)) + 1
            store.update_stage("transfer", mismatches=n)
            if n >= 2:
                raise IntegrityFailure(f"{a.name}: SHA-256 mismatch after transfer (source {a.sha256}, backup {sha}), repeated", "checksum_mismatch")
            raise ChecksumMismatch(f"{a.name}: SHA-256 mismatch after transfer; transferring again")
        done[a.name] = {"sha256": sha, "size": a.size}
        store.update_stage("transfer", detail={"files": done})
    return {"files": done, "bytes": sum(a.size for a in arts)}


def _verify(ctx: JobContext, provider: ApplicationBackupProvider, pctx: ProviderContext, store: ExecutionStore, arts: list[RemoteArtifact]) -> dict[str, Any]:
    local = {a.name: pctx.job_dir / SUBDIR / a.name for a in arts}
    rep = provider.verify(pctx, local)
    for c in rep.checks:
        ctx.log("INFO" if c["ok"] else "WARNING", f"verify {c['name']}: {c.get('detail', '')}")
    if not rep.structure_ok:
        for a in arts:
            ctx.update_resource(_resource_kind(a), a.name, archive="failed", status="failed")
        raise IntegrityFailure("archive verification failed: " + " | ".join(rep.failures), "archive_invalid")
    cov = rep.facts.get("configuration_coverage") or {}
    for a in arts:
        kind = _resource_kind(a)
        ctx.update_resource(kind, a.name, archive="passed", restore="not_tested", application="passed" if a.kind == "application_archive" else "not_applicable",
                            details={"facts": rep.facts} if a.kind == "application_archive" else {})  # fmt: skip
    if cov.get("included") and cov.get("missing"):
        ctx.warn(f"configuration backup is incomplete: missing {', '.join(cov['missing'])}. A restored GitLab may not be able to decrypt stored secrets.")
        _notify(ctx, "app_config_incomplete", "Configuration backup incomplete", f"missing: {', '.join(cov['missing'])}")
    if rep.facts.get("version_mismatch"):
        ctx.warn("the GitLab version inside the archive differs from the version discovered before the backup (an upgrade during the backup?)")
    if rep.facts.get("missing_components"):
        ctx.warn(f"archive has no member for component(s): {', '.join(rep.facts['missing_components'])}")
    files = []
    for a in arts:
        sha = sha256_file(pctx.job_dir / SUBDIR / a.name)
        files.append({"path": f"{SUBDIR}/{a.name}", "resource": a.name, "size_bytes": a.size, "source_sha256": a.sha256, "destination_sha256": sha, "verified": sha == a.sha256, "unstable": False})
    store.merge("info", files=files, verification={"facts": rep.facts, "checks": rep.checks})
    return {"checks": len(rep.checks), "facts": {k: v for k, v in rep.facts.items() if k != "backup_information"}}


def _commit(ctx: JobContext, provider: ApplicationBackupProvider, runner: StageRunner, pctx: ProviderContext, store: ExecutionStore, run: Run) -> str:
    info = store.get()["info"]
    run.files = list(info.get("files") or [])
    desc = provider.describe(pctx)
    quiesced = desc["consistency_class"] == ConsistencyClass.APPLICATION_QUIESCED.value
    ver = info.get("verification") or {}
    cov = (ver.get("facts") or {}).get("configuration_coverage") or {}
    backup_info = (ver.get("facts") or {}).get("backup_information") or {}
    st = ctx.settings
    arts = [RemoteArtifact.from_dict(a) for a in store.get()["artifacts"]]
    run.guarantees = GUARANTEE_QUIESCED if quiesced else GUARANTEE_NATIVE
    run.consistency_label = desc["consistency_class"].lower()
    run.consistency_class = desc["consistency_class"]
    run.verification_class = VerificationClass.STRUCTURE_VERIFIED.value if run.files and all(f["verified"] for f in run.files) else VerificationClass.CHECKSUM_VERIFIED.value
    run.verification_extra = {"restore_test_status": "not_tested", "restore_test_passed": False, "structure_verified": True}
    app_block = {**desc["application"], "backup_version": backup_info.get("gitlab_version"), "backup_created_at": backup_info.get("backup_created_at")}
    run.application = {"provider": pctx.app.type, "execution_id": pctx.execution_id, **app_block}
    started = ctx.started_at()
    run.manifest_extra = {
        "provider": pctx.app.type,
        "execution_id": pctx.execution_id,
        "application": app_block,
        "consistency": {"class": desc["consistency_class"], "atomic_snapshot": desc["atomic_snapshot"], "guarantee": run.guarantees},
        "artifacts": [{"name": a.name, "kind": a.kind, "size": a.size, "sha256": a.sha256, "sensitive": bool(a.meta.get("sensitive"))} for a in arts],
        "configuration_coverage": cov,
        "recovery_inventory": {"before": info.get("inventory_before") or {}, "after": info.get("inventory_after") or {}},
        "external_dependencies": desc["external_dependencies"],
        "skipped_components": desc["skipped_components"],
        "recovery_requirements": desc["recovery_requirements"],
        "remote_generation_runs": int(store.get()["remote"].get("generation_runs", 1)),
        "timing": {"started_at": started.isoformat(), "duration_s": round((datetime.now(UTC) - started).total_seconds(), 1)},
        "stages": {k: {kk: v.get(kk) for kk in ("status", "attempts", "reused", "duration_s")} for k, v in store.get()["stages"].items()},
    }
    if st.storage_mode != "restic" and pctx.app.include_config:
        ctx.warn("storage_mode=filesystem: the configuration archive (including gitlab-secrets.json) is stored unencrypted")
    box: dict[str, str] = {}

    def commit() -> dict[str, Any]:
        box["final"] = pipeline.stage_commit(run)
        return {"final": box["final"]}

    runner.run("commit", commit, job_state="REPOSITORY_COMMIT", retry=False, reuse=lambda r: False)
    missing = [d for d in desc["external_dependencies"] if d["coverage"] != "native" and not d.get("acknowledged")]
    if missing:
        ctx.warn("external dependencies without backup coverage: " + ", ".join(d["name"] for d in missing))
        _notify(ctx, "app_dependency_missing", "GitLab external dependencies are not covered", "; ".join(f"{d['name']} ({d['coverage']})" for d in missing),
                key=f"app_dependency_missing:{ctx.cfg.id}:{','.join(sorted(d['id'] for d in missing))}")
    _hook(ctx, pctx, store, "after_storage")
    return box["final"]


def _cleanup(ctx: JobContext, provider: ApplicationBackupProvider, runner: StageRunner, pctx: ProviderContext, store: ExecutionStore) -> None:
    """After the snapshot is durably stored (and only then) the remote leftovers are removed. A failure here never fails the backup."""
    try:
        runner.run("cleanup", lambda: provider.cleanup(pctx, committed=True) or {}, retry=False, reuse=lambda r: False)
    except (JobCancelled, Cancelled):
        raise
    except Exception as e:  # noqa: BLE001
        ctx.warn(f"remote cleanup incomplete (it is retried by the next run): {type(e).__name__}: {e}")
        store.mark("completed", remote_cleaned=False)


def _on_failure(ctx: JobContext, provider: ApplicationBackupProvider, pctx: ProviderContext, store: ExecutionStore, e: BaseException) -> None:
    """Never leaves a maintenance mode active. Remote artifacts of a still-resumable execution are kept."""
    resumable = isinstance(e, TransientFailure) or (isinstance(e, CommandError) and e.transient) or isinstance(e, TransientStageError)
    cancelled = isinstance(e, (JobCancelled, Cancelled, InterruptedError))
    if cancelled:
        with session_scope() as s:
            requested = bool(s.scalar(select(Job.cancel_requested).where(Job.id == ctx.job_id)))
        resumable = not requested  # a graceful worker shutdown re-queues the job
    try:
        provider.cleanup(pctx, committed=False)
    except Exception as ce:  # noqa: BLE001
        ctx.log("WARNING", f"cleanup after failure incomplete: {type(ce).__name__}: {ce}")
    if resumable:
        return
    store.mark("cancelled" if cancelled else "failed")
    if isinstance(e, PermanentFailure):
        specific = {"remote_state_unknown": ("app_remote_state_unknown", "GitLab backup state unknown"), "gitlab_backup_failed": ("app_generation_failed", "GitLab native backup failed")}.get(e.code)
        if specific:
            _notify(ctx, specific[0], specific[1], str(e))
            e.notified = True  # type: ignore[attr-defined]  # the worker then skips its generic backup_failed notification
        elif e.code == "preflight_source" and "source disk space" in str(e):
            _notify(ctx, "low_storage", "Not enough disk space on the GitLab host", str(e))
            e.notified = True  # type: ignore[attr-defined]
    try:
        _hook(ctx, pctx, store, "on_cancel" if cancelled else "on_failure")
    except Exception as he:  # noqa: BLE001
        ctx.log("WARNING", f"{'on_cancel' if cancelled else 'on_failure'} hook did not run: {type(he).__name__}")
    _tidy_remote(ctx, provider, pctx, store)


def _tidy_remote(ctx: JobContext, provider: ApplicationBackupProvider, pctx: ProviderContext, store: ExecutionStore) -> None:
    """Try to remove the execution's remote leftovers immediately; anything still running is left for the next run's reconciliation."""
    from .gitlab import remote as glr

    try:
        rem = store.get()["remote"]
        name = rem.get("name")
        if not name or not rem.get("remote_dir"):
            return
        if glr.probe(pctx.ssh, rem["remote_dir"], name)["state"] in ("running",):
            return
        cid = glr.resolve_container(pctx.ssh, pctx.app)
        if glr.container_runs(pctx.ssh, cid, name):
            return
        provider._remove_remote(pctx.ssh, pctx.app, cid, rem["remote_dir"], name)  # type: ignore[attr-defined]
        store.mark(store.get()["status"], remote_cleaned=True)
    except Exception as e:  # noqa: BLE001
        ctx.log("INFO", f"remote leftovers kept for the next run's reconciliation: {type(e).__name__}")


def _notify(ctx: JobContext, event: str, title: str, body: str, *, key: str | None = None) -> None:
    """One notification per execution and event (the dedup key contains the job id), never for each transient retry."""
    from ...monitoring import notify

    try:
        notify.notify(event, f"{title}: {ctx.cfg.name}", f"Job {ctx.job_id}: {body}", source_id=ctx.cfg.id, dedup_key=key or f"{event}:{ctx.cfg.id}:{ctx.job_id}")
    except Exception:  # noqa: BLE001
        ctx.log("WARNING", f"notification {event} could not be sent")


__all__ = ["execute_application_backup"]

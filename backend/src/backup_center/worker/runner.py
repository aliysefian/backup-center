"""Worker process: claims jobs, keeps leases alive, executes the pipeline, classifies failures."""

from __future__ import annotations

import logging
import os
import signal
import socket
import threading
import uuid
from datetime import timedelta

from pydantic import ValidationError
from sqlalchemy import select

from ..backup.pipeline import IntegrityFailure, PermanentFailure, TransientFailure, execute_backup, quarantine
from ..core.config import SourceConfig, get_settings
from ..core.db import session_scope
from ..models import CloudRecoveryJob, Heartbeat, Job, ReplicationJob, Snapshot, Source, SourceRevision
from ..models.base import utcnow
from ..monitoring import notify
from ..providers.proc import Cancelled, CommandError
from ..services import cloud_recovery, offsite
from ..services import jobs as jobsvc
from ..services.policy import Deferred
from ..storage.layout import StorageError
from .context import JobCancelled, JobContext
from .kinds import KINDS

log = logging.getLogger("worker")


class Worker:
    def __init__(self) -> None:
        self.owner = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.settings = get_settings()
        self.stop = threading.Event()
        self.current: JobContext | None = None
        self._hb: threading.Thread | None = None
        self._rep: list[threading.Thread] = []
        self._cloud_lock = threading.Lock()
        self.replication_jobs: set[str] = set()
        self.cloud_recovery_jobs: set[str] = set()

    # ---------------------------------------------------------------------------------------------------
    def _heartbeat_loop(self) -> None:
        while not self.stop.wait(self.settings.heartbeat_seconds):
            try:
                with session_scope() as s:
                    row = s.get(Heartbeat, f"worker:{self.owner}")
                    info = {"job": self.current.job_id if self.current else None}
                    if row:
                        row.at, row.info = utcnow(), info
                    else:
                        s.add(Heartbeat(component=f"worker:{self.owner}", at=utcnow(), info=info))
                ctx = self.current
                if ctx and not jobsvc.heartbeat(ctx.job_id, self.owner):
                    log.error("lease lost for job %s", ctx.job_id)
                    ctx.lost_lease = True
                with self._cloud_lock:
                    replication_jobs = list(self.replication_jobs)
                    recovery_jobs = list(self.cloud_recovery_jobs)
                for jid in replication_jobs:
                    offsite.heartbeat(jid, self.owner, self.settings)
                for jid in recovery_jobs:
                    cloud_recovery.heartbeat(jid, self.owner, self.settings)
            except Exception:  # noqa: BLE001
                log.exception("heartbeat failed")

    def install_signals(self) -> None:
        def handler(signum, _frame):  # noqa: ANN001
            log.info("signal %s: finishing gracefully", signum)
            self.stop.set()
            if self.current:
                self.current._cancelled = True  # stop at next checkpoint; job is re-queued, not cancelled

        signal.signal(signal.SIGTERM, handler)
        signal.signal(signal.SIGINT, handler)

    def run_forever(self) -> None:
        self.install_signals()
        self._hb = threading.Thread(target=self._heartbeat_loop, daemon=True)
        self._hb.start()
        for i in range(self.settings.offsite_workers):
            thread = threading.Thread(target=self._replication_loop, name=f"offsite-{i}", daemon=True)
            thread.start()
            self._rep.append(thread)
        log.info("worker %s started", self.owner)
        while not self.stop.is_set():
            try:
                jobsvc.recover_stale()
                jid = jobsvc.claim_next(self.owner)
                if jid:
                    self.execute(jid)
                    continue
            except Exception:  # noqa: BLE001
                log.exception("worker loop error")
            self.stop.wait(2.0)
        for thread in self._rep:
            thread.join(timeout=10)
        log.info("worker stopped")

    def _replication_loop(self) -> None:
        while not self.stop.is_set():
            try:
                recovery_id = cloud_recovery.claim(self.owner, self.settings)
                if recovery_id:
                    with self._cloud_lock:
                        self.cloud_recovery_jobs.add(recovery_id)
                    try:
                        with session_scope() as s:
                            cloud_job = s.get(CloudRecoveryJob, recovery_id)
                            if cloud_job is None:
                                raise RuntimeError("claimed cloud recovery job disappeared")
                            check = cloud_job.kind == "VERIFY"
                        report = (cloud_recovery.verify_remote if check else cloud_recovery.recover)(recovery_id, self.settings, self.stop.is_set)
                        cloud_recovery.finish(recovery_id, self.owner, result=report)
                    except Exception as e:  # noqa: BLE001
                        log.warning("cloud recovery %s failed: %s", recovery_id, type(e).__name__)
                        cloud_recovery.finish(recovery_id, self.owner, error=e)
                        if not isinstance(e, InterruptedError):
                            notify.notify("offsite_recovery_failed", "Cloud recovery failed", f"Recovery job {recovery_id} failed: {type(e).__name__}", dedup_key=f"offsite_recovery_failed:{recovery_id}")
                    finally:
                        with self._cloud_lock:
                            self.cloud_recovery_jobs.discard(recovery_id)
                    continue
                jid = offsite.claim(self.owner, self.settings)
                if jid:
                    with self._cloud_lock:
                        self.replication_jobs.add(jid)
                    try:
                        result = offsite.replicate(jid, self.owner, self.settings, should_cancel=self.stop.is_set)
                        offsite.finish(jid, self.owner, result=result, st=self.settings)
                    except Exception as e:  # noqa: BLE001
                        log.warning("offsite replication %s failed: %s", jid, type(e).__name__)
                        offsite.finish(jid, self.owner, error=e, st=self.settings)
                        with session_scope() as s:
                            rep = s.get(ReplicationJob, jid)
                            failed = (rep.repository_id, rep.snapshot_id, rep.error) if rep and rep.state == "FAILED" else None
                        if failed:
                            notify.notify("offsite_replication_failed", "Offsite replication failed", f"Repository {failed[0]}, snapshot {failed[1]}: {failed[2]}", dedup_key=f"offsite_replication_failed:{jid}")
                    finally:
                        with self._cloud_lock:
                            self.replication_jobs.discard(jid)
                    continue
            except Exception:  # noqa: BLE001
                log.exception("replication queue error")
            self.stop.wait(2.0)

    # ---------------------------------------------------------------------------------------------------
    def run_one(self) -> bool:
        """Claim and execute a single job (used by tests and the CLI)."""
        jid = jobsvc.claim_next(self.owner)
        if jid:
            self.execute(jid)
        return bool(jid)

    def execute(self, job_id: str) -> None:
        with session_scope() as s:
            job = s.get(Job, job_id)
            assert job
            kind, source_id, revision = job.kind, job.source_id, job.config_revision
            rev = s.get(SourceRevision, (source_id, revision))
            src = s.get(Source, source_id)
            cfg_json = rev.config if rev else (src.config if src else None)
        if cfg_json is None:
            self._finish_failed(job_id, PermanentFailure("source no longer exists", "no_source"))
            return
        try:
            cfg = SourceConfig.from_stored(cfg_json)
        except ValidationError as e:
            self._finish_failed(job_id, PermanentFailure(f"stored source configuration (revision {revision}) is invalid: {e.error_count()} error(s): {str(e)[:600]}", "invalid_config"))
            return
        ctx = JobContext(job_id, self.owner, self.settings, cfg, revision)
        self.current = ctx
        ctx.log("INFO", f"job {job_id} ({kind}) started on {self.owner}")
        try:
            final = execute_backup(ctx) if kind == "backup" else KINDS[kind](ctx)
            ctx.close_stage()
            self._finish_ok(ctx, final)
        except Deferred as e:
            ctx.close_stage()
            self._finish_deferred(ctx, e)
        except (JobCancelled, Cancelled, InterruptedError):
            ctx.close_stage()
            self._finish_cancelled(ctx)
        except IntegrityFailure as e:
            ctx.close_stage()
            self._finish_quarantined(ctx, e)
        except TransientFailure as e:
            ctx.close_stage()
            self._finish_transient(ctx, str(e), "unreachable")
        except CommandError as e:
            ctx.close_stage()
            if e.transient:
                self._finish_transient(ctx, str(e), "command")
            else:
                self._finish_failed(job_id, PermanentFailure(str(e), "command_failed"), ctx)
        except StorageError as e:
            ctx.close_stage()
            self._finish_failed(job_id, PermanentFailure(str(e), "storage"), ctx)
        except PermanentFailure as e:
            ctx.close_stage()
            self._finish_failed(job_id, e, ctx)
        except Exception as e:  # noqa: BLE001
            log.exception("unexpected job failure")
            ctx.close_stage()
            self._finish_failed(job_id, PermanentFailure(f"unexpected error: {type(e).__name__}: {e}", "internal"), ctx)
        finally:
            self.current = None

    # ---------------------------------------------------------------------------------------------------
    def _finish_ok(self, ctx: JobContext, final: str) -> None:
        with session_scope() as s:
            job = s.get(Job, ctx.job_id)
            assert job
            job.warnings = list(dict.fromkeys([*(job.warnings or []), *ctx.warnings]))
            jobsvc.transition(s, job, final, "finished")
            kind, src_id, size = job.kind, job.source_id, job.size_bytes
        ctx.log("INFO", f"job finished: {final}")
        if kind == "backup":
            try:
                with session_scope() as s:
                    finished = s.get(Job, ctx.job_id)
                    if finished and finished.snapshot_id:
                        snap = s.get(Snapshot, finished.snapshot_id)
                        if snap:
                            offsite.enqueue_snapshot(s, snap)
            except Exception:  # noqa: BLE001
                log.exception("could not enqueue cloud copies for snapshot from job %s", ctx.job_id)
            with session_scope() as s:
                src = s.get(Source, src_id)
                if src:
                    src.health, src.health_checked_at = "ok", utcnow()
            notify.resolve(f"backup_failed:{src_id}")
            notify.resolve(f"source_unreachable:{src_id}")
            notify.notify("backup_success", f"Backup of {ctx.cfg.name} {'completed' if final == 'COMPLETED' else 'completed with warnings'}",
                          f"Job {ctx.job_id}: {final}. Size {size} bytes.\n" + "\n".join(ctx.warnings), source_id=src_id, dedup_key=f"backup_success:{src_id}:{ctx.job_id}")  # fmt: skip

    def _finish_deferred(self, ctx: JobContext, e: Deferred) -> None:
        """Resource-aware scheduling: back to the queue for later. Not a failure, not a retry, and the attempt does not count."""
        now = utcnow()
        with session_scope() as s:
            job = s.get(Job, ctx.job_id)
            assert job
            params = dict(job.params or {})
            params.setdefault("first_deferred_at", now.isoformat())
            job.params = params
            job.available_at = now + timedelta(seconds=e.delay_seconds)
            job.deferred_until, job.deferral_reason = job.available_at, e.reason[:300]
            job.lease_owner, job.lease_expires_at, job.attempt = None, None, max(job.attempt - 1, 0)
            jobsvc.transition(s, job, "QUEUED", f"deferred: {e.reason}"[:300])
            src_id = job.source_id
        ctx.log("WARNING", f"deferred for {e.delay_seconds}s: {e.reason}")
        notify.notify("resource_deferral", f"Backup of {ctx.cfg.name} deferred", e.reason, source_id=src_id, dedup_key=f"resource_deferral:{ctx.job_id}")

    def _finish_cancelled(self, ctx: JobContext) -> None:
        shutting_down = self.stop.is_set()
        with session_scope() as s:
            job = s.get(Job, ctx.job_id)
            assert job
            if shutting_down and not job.cancel_requested:
                # graceful shutdown: hand the job back to the queue (resumes from mirror + remote retry)
                jobsvc.transition(s, job, "INTERRUPTED", "worker shutting down")
                job.lease_owner, job.lease_expires_at, job.attempt = None, None, max(job.attempt - 1, 0)
                jobsvc.transition(s, job, "QUEUED", "re-queued after graceful shutdown")
                return
            jobsvc.transition(s, job, "CANCELLED", "cancelled by request")
        self._cleanup_staging(ctx)
        ctx.log("WARNING", "job cancelled")

    def _finish_transient(self, ctx: JobContext, msg: str, code: str) -> None:
        st = self.settings
        with session_scope() as s:
            job = s.get(Job, ctx.job_id)
            assert job
            job.retry_count += 1
            can_retry = job.retry_count <= st.retry_attempts
            job.error = {"code": code, "message": msg[:1500], "transient": True, "retry": job.retry_count}
            if can_retry:
                delay = jobsvc.backoff_seconds(job.retry_count)
                job.available_at = utcnow() + timedelta(seconds=delay)
                job.lease_owner, job.lease_expires_at = None, None
                jobsvc.transition(s, job, "RETRYING", f"transient failure, retry {job.retry_count}/{st.retry_attempts} in {int(delay)}s")
            else:
                jobsvc.transition(s, job, "FAILED", "transient failure, retries exhausted")
            src_id, kind = job.source_id, job.kind
        ctx.log("ERROR", f"{msg} -> {'retrying' if can_retry else 'giving up'}")
        if code == "unreachable":
            with session_scope() as s:
                src = s.get(Source, src_id)
                if src:
                    src.health, src.health_checked_at = "unreachable", utcnow()
        if not can_retry:
            # staging of failed jobs is kept for `failed_staging_days` (diagnostics) and removed by the scheduler
            if kind == "backup":
                ev = "source_unreachable" if code == "unreachable" else "backup_failed"
                notify.notify(ev, f"Backup of {ctx.cfg.name} failed", f"Job {ctx.job_id}: {msg}", source_id=src_id)

    def _finish_failed(self, job_id: str, err: PermanentFailure, ctx: JobContext | None = None) -> None:
        with session_scope() as s:
            job = s.get(Job, job_id)
            assert job
            job.error = {"code": err.code, "message": str(err)[:3000], "transient": False}
            jobsvc.transition(s, job, "FAILED", str(err)[:300])
            src_id, kind = job.source_id, job.kind
        jobsvc.log_event(job_id, "ERROR", f"job failed [{err.code}]: {err}")
        if kind in ("backup", "repository_check") and not getattr(err, "notified", False):  # application runs already sent a specific event
            ev = "repository_corruption" if kind == "repository_check" else "backup_failed"
            name = ctx.cfg.name if ctx else src_id
            notify.notify(ev, f"{kind.replace('_', ' ').title()} of {name} failed", f"Job {job_id}: [{err.code}] {err}", source_id=src_id)

    def _finish_quarantined(self, ctx: JobContext, err: IntegrityFailure) -> None:
        dest = None
        try:
            dest = quarantine(ctx, err) if ctx.job_id and self._job_kind(ctx) == "backup" else None
        except Exception as e:  # noqa: BLE001
            ctx.log("ERROR", f"could not move artifacts to quarantine: {e}")
        with session_scope() as s:
            job = s.get(Job, ctx.job_id)
            assert job
            job.error = {"code": err.code, "message": str(err)[:3000], "transient": False, "quarantine": str(dest) if dest else None}
            job.integrity_status = "failed"
            if err.code == "restore_failed":
                job.restore_status = "failed"
            kind = job.kind
            jobsvc.transition(s, job, "QUARANTINED" if kind == "backup" else "FAILED", str(err)[:300])
            src_id = job.source_id
        ctx.log("ERROR", f"INTEGRITY FAILURE [{err.code}]: {err}" + (f" (artifacts quarantined at {dest})" if dest else ""))
        ev = {"restore_failed": "restore_failed", "repository_corruption": "repository_corruption"}.get(err.code, "checksum_mismatch")
        notify.notify(ev, f"Integrity failure for {ctx.cfg.name}", f"Job {ctx.job_id}: [{err.code}] {err}", source_id=src_id)

    @staticmethod
    def _job_kind(ctx: JobContext) -> str:
        with session_scope() as s:
            return s.scalar(select(Job.kind).where(Job.id == ctx.job_id)) or "backup"

    def _cleanup_staging(self, ctx: JobContext) -> None:
        # keep the mirror (it makes the next run incremental); drop the per-job tree
        import shutil

        p = ctx.settings.staging_dir / ctx.cfg.id / ctx.job_id
        if p.exists() and self._job_kind(ctx) == "backup":
            shutil.rmtree(p, ignore_errors=True)


def main() -> None:
    from ..core.logging import setup_logging

    setup_logging("worker")
    Worker().run_forever()


if __name__ == "__main__":
    main()

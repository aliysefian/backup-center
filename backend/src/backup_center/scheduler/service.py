"""Scheduler process: leader-locked, persistent next-run times, enqueues jobs only (never executes backups)."""

from __future__ import annotations

import logging
import os
import random
import shutil
import signal
import socket
import threading
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select

from ..core.config import SourceConfig, get_settings
from ..core.db import session_scope
from ..models import (
    ACTIVE_STATES,
    CloudRecoveryJob,
    ExportStatus,
    Heartbeat,
    Job,
    Lease,
    RemoteRecoveryPoint,
    ReplicationJob,
    Snapshot,
    Source,
    StorageRepository,
    Verification,
)
from ..models.base import new_id, utcnow
from ..monitoring import notify
from ..services import jobs as jobsvc
from ..services.setup_check import in_maintenance_window
from .timeutil import next_occurrence_of_any

log = logging.getLogger("scheduler")

REPO_CHECKS = (("metadata", timedelta(days=7)), ("sampled", timedelta(days=30)), ("full", timedelta(days=90)))


class Scheduler:
    def __init__(self) -> None:
        self.owner = f"{socket.gethostname()}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.settings = get_settings()
        self.stop = threading.Event()
        self._last_maint = 0.0

    def acquire_leadership(self) -> bool:
        now = utcnow()
        with session_scope() as s:
            lease = s.get(Lease, "scheduler")
            if lease is None:
                s.add(Lease(name="scheduler", owner=self.owner, expires_at=now + timedelta(seconds=45)))
                return True
            if lease.owner == self.owner or lease.expires_at < now:
                lease.owner, lease.expires_at = self.owner, now + timedelta(seconds=45)
                return True
            return False

    def release(self) -> None:
        with session_scope() as s:
            lease = s.get(Lease, "scheduler")
            if lease and lease.owner == self.owner:
                s.delete(lease)

    def tick(self) -> dict:
        """One scheduling pass. Returns a summary (for tests)."""
        out: dict[str, Any] = {"leader": False, "enqueued": [], "skipped": []}
        with session_scope() as s:
            hb = s.get(Heartbeat, "scheduler")
            if hb:
                hb.at = utcnow()
            else:
                s.add(Heartbeat(component="scheduler", at=utcnow()))
        if not self.acquire_leadership():
            return out
        out["leader"] = True
        jobsvc.recover_stale()
        now = utcnow()
        with session_scope() as s:
            sources = s.scalars(select(Source).where(Source.enabled.is_(True))).all()
            for src in sources:
                cfg = SourceConfig.from_stored(src.config)
                sch = cfg.schedule
                if not sch.enabled:
                    src.next_run_at = None
                    continue
                if src.next_run_at is None:
                    src.next_run_at = next_occurrence_of_any(sch.times, sch.timezone, now)
                    continue
                if src.next_run_at > now:
                    continue
                due = src.next_run_at
                lateness = (now - due).total_seconds()
                misfired = lateness > self.settings.misfire_grace_seconds
                if misfired and sch.misfire_policy == "skip":
                    src.next_run_at = next_occurrence_of_any(sch.times, sch.timezone, now)
                    src.last_scheduled_at = due
                    out["skipped"].append(src.id)
                    log.warning("missed schedule for %s by %ds: skipped per policy", src.id, lateness)
                    continue
                from ..services import policy as polsvc

                pol = polsvc.server_policy_of_source(s, src.config)
                jitter = random.uniform(0, pol.jitter_seconds) if pol and pol.jitter_seconds else 0  # spread simultaneous starts on one server
                try:
                    with s.begin_nested():
                        j = jobsvc.enqueue(s, src.id, trigger="scheduled", schedule_key=f"{src.id}:{due.isoformat()}", params={"misfire": misfired, "scheduled_for": due.isoformat()}, delay_seconds=jitter)
                    out["enqueued"].append(j.id)
                except jobsvc.ActiveJobExists as e:
                    blocker = s.get(Job, e.job_id)
                    if blocker is not None and blocker.kind != "backup" and not misfired:
                        # a maintenance job (check / retention / verify ...) holds the source: retry on the next tick
                        # instead of losing today's backup; once the grace period is exceeded the misfire policy applies
                        out["deferred"] = [*out.get("deferred", []), src.id]
                        continue
                    out["skipped"].append(src.id)
                    log.info("schedule for %s skipped: a backup is already active/enqueued", src.id)
                # always advance to the next *future* occurrence: at most one catch-up job, never a backlog
                src.next_run_at = next_occurrence_of_any(sch.times, sch.timezone, now)
                src.last_scheduled_at = due
        from ..services import groups as groupsvc
        from ..services import infrastructure as infrasvc

        with session_scope() as s:
            out["discoveries_started"] = infrasvc.enqueue_due_discoveries(s)
            from ..services import export as exportsvc

            out["export_discoveries_started"] = exportsvc.enqueue_due_discoveries(s)
            out["export_imports_started"] = exportsvc.enqueue_pending_imports(s)
        out["group_runs_started"] = groupsvc.advance_all()  # Backup Groups: advance running runs, start scheduled ones
        return out

    # ------------------------------------------------------------------------------------------ maintenance
    def maintenance(self) -> None:
        st = self.settings
        now = utcnow()
        # Notifications use their own database sessions: never call them while holding this transaction
        # (SQLite has a single writer; that would deadlock against ourselves until busy_timeout expires).
        alerts: list[tuple[str, str, str, str]] = []
        resolve: list[str] = []
        offsite_state: list[tuple[str, str, str, bool]] = []  # (dedup key, title, body, stale)
        with session_scope() as s:
            sources = s.scalars(select(Source).where(Source.enabled.is_(True))).all()
            for src in sources:
                cfg = SourceConfig.from_stored(src.config)
                last = s.scalar(select(func.max(Snapshot.created_at)).where(Snapshot.source_id == src.id))
                rpo = timedelta(hours=cfg.rpo_hours(st.freshness_hours))  # per-source recovery point objective
                if last is not None and (now - last) > rpo and cfg.schedule.enabled:
                    alerts.append(("missing_backup", f"No verified backup of {cfg.name} for {int((now - last).total_seconds() // 3600)}h",
                                   "The last verified backup is older than the freshness threshold.", src.id))  # fmt: skip
                elif last is None and cfg.schedule.enabled and (now - src.created_at) > rpo:
                    alerts.append(("missing_backup", f"{cfg.name} has never had a verified backup",
                                   f"Source created {src.created_at:%Y-%m-%d %H:%M} UTC; no verified snapshot exists yet.", src.id))  # fmt: skip
                elif last is not None:
                    resolve.append(f"missing_backup:{src.id}")
                self._source_alerts(s, src, cfg, alerts, resolve)
                if cfg.application is not None and cfg.application.type == "export_import" and cfg.application.export_source_id:
                    self._export_alerts(s, src, cfg, alerts, resolve, now)
                # periodic health check, repository check, retention (only when idle)
                active = s.scalar(select(Job.id).where(Job.source_id == src.id, Job.state.in_(ACTIVE_STATES), Job.kind != "connection_test"))
                if active:
                    continue
                self._maybe(s, src.id, "connection_test", timedelta(hours=1), {})
                first = s.scalar(select(func.min(Snapshot.created_at)).where(Snapshot.source_id == src.id))
                window_open = in_maintenance_window(st, now)  # heavy jobs (full checks, prune) wait for the maintenance window
                for level, every in REPO_CHECKS if window_open else ():
                    last_chk = s.scalar(select(func.max(Verification.started_at)).where(Verification.source_id == src.id, Verification.kind == "repository_check", Verification.level == level))
                    ref = max(x for x in (last_chk, first) if x is not None) if first is not None else None
                    # first check is due one interval after the first snapshot exists (a fresh install is not checked at once)
                    if ref is not None and now - ref > every and (st.storage_mode == "restic" or level == "full"):
                        self._maybe(s, src.id, "repository_check", every, {"level": level, "subset": "10%"}, force_due=True)
                        break
                # retention runs after SCHEDULED backups only (manual / CLI runs never prune)
                last_sched = s.scalar(select(func.max(Job.finished_at)).where(Job.source_id == src.id, Job.kind == "backup", Job.trigger == "scheduled", Job.state.in_(("COMPLETED", "COMPLETED_WITH_WARNINGS"))))
                last_ret = s.scalar(select(func.max(Job.created_at)).where(Job.source_id == src.id, Job.kind == "retention"))
                if window_open and last_sched is not None and (last_ret is None or last_sched > last_ret):
                    self._maybe(s, src.id, "retention", timedelta(0), {"prune": True}, force_due=False)
            for repo in s.scalars(select(StorageRepository).where(StorageRepository.enabled.is_(True))):
                latest = s.scalars(select(ReplicationJob).where(ReplicationJob.repository_id == repo.id,
                    ReplicationJob.state == "COMPLETED").order_by(ReplicationJob.finished_at.desc()).limit(1)).first()
                imported = s.scalars(select(RemoteRecoveryPoint).where(RemoteRecoveryPoint.repository_id == repo.id)
                    .order_by(RemoteRecoveryPoint.imported_at.desc()).limit(1)).first()
                snapshot_id = latest.snapshot_id if latest else imported.snapshot_id if imported else None
                assigned = [x for x in sources if (repo.assignments or {}).get(x.id)]
                if assigned:
                    # an offsite copy may lag the local backup, but not by more than twice the loosest assigned objective
                    limit = timedelta(hours=2 * max(SourceConfig.from_stored(x.config).rpo_hours(st.freshness_hours) for x in assigned))
                    newest = latest.finished_at if latest else None
                    stale = now - (newest or repo.created_at) > limit  # a new repository gets the full limit for its first copy
                    since = f"{int((now - newest).total_seconds() // 3600)}h ago" if newest else "never"
                    offsite_state.append((f"offsite_stale:{repo.id}", f"Offsite copy to {repo.name} is stale",
                                          f"The newest completed offsite copy finished {since}; the limit is {int(limit.total_seconds() // 3600)}h.", stale))
                first = latest.finished_at if latest else imported.imported_at if imported else None
                if not snapshot_id or not first:
                    continue
                for kind, interval in (("VERIFY", timedelta(days=7)), ("RECOVER", timedelta(days=30))):
                    last = s.scalar(select(func.max(CloudRecoveryJob.created_at)).where(
                        CloudRecoveryJob.repository_id == repo.id, CloudRecoveryJob.kind == kind))
                    if now - (last or first) > interval:
                        s.add(CloudRecoveryJob(id=new_id(), repository_id=repo.id, snapshot_id=snapshot_id, kind=kind,
                                               result={"temporary": True} if kind == "RECOVER" else None))
        for event, title, body, sid in alerts:
            notify.notify(event, title, body, source_id=sid)
        for key in resolve:
            notify.resolve(key)
        for key, title, body, stale in offsite_state:
            if stale:
                notify.notify("offsite_stale", title, body, dedup_key=key)
            else:
                notify.resolve(key)
        self._storage_alerts()
        self._metadata_backup()
        self._external_heartbeat()
        self._cleanup()
        self._prune_heartbeats()

    def _source_alerts(self, s, src: Source, cfg: SourceConfig, alerts: list, resolve: list) -> None:  # noqa: ANN001
        """Per-source conditions beyond a missing backup: each raises an alert and clears itself when the condition ends."""
        sid = src.id

        def raise_or_clear(event: str, active: bool, title: str, body: str) -> None:
            if active:
                alerts.append((event, title, body, sid))
            else:
                resolve.append(f"{event}:{sid}")

        recent = s.scalars(select(Job).where(Job.source_id == sid, Job.kind == "backup", Job.state.in_(("COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED", "QUARANTINED"))).order_by(Job.created_at.desc()).limit(3)).all()
        warned = len(recent) == 3 and all(j.state == "COMPLETED_WITH_WARNINGS" for j in recent)
        raise_or_clear("repeated_warnings", warned, f"{cfg.name}: the last 3 backups all finished with warnings",
                       "; ".join(dict.fromkeys(w for j in recent for w in (j.warnings or [])))[:500] or "See the job warnings.")
        last = s.scalars(select(Snapshot).where(Snapshot.source_id == sid, Snapshot.status != "expired").order_by(Snapshot.created_at.desc())).first()
        exp = ((last.verification or {}).get("expectations") or {}) if last else {}
        raise_or_clear("shrinking_backup", exp.get("status") == "suspect", f"{cfg.name}: the newest backup looks incomplete",
                       "; ".join(f["message"] for f in exp.get("findings", []) if f.get("suspect"))[:500])
        checks = s.scalars(select(Verification).where(Verification.source_id == sid, Verification.kind == "repository_check").order_by(Verification.started_at.desc()).limit(2)).all()
        raise_or_clear("repository_check_failed", len(checks) == 2 and all(c.status == "failed" for c in checks), f"{cfg.name}: repository checks keep failing",
                       "The last two repository checks failed. Do not prune until a check passes.")
        drill = s.scalars(select(Verification).where(Verification.source_id == sid, Verification.kind == "recovery_drill").order_by(Verification.started_at.desc())).first()
        raise_or_clear("recovery_drill_failed", bool(drill and drill.status == "failed"), f"{cfg.name}: the latest offsite recovery drill failed",
                       f"Drill finished {drill.finished_at:%Y-%m-%d %H:%M} UTC without a verified restore." if drill and drill.finished_at else "The drill did not complete.")

    def _export_alerts(self, s, src: Source, cfg: SourceConfig, alerts: list, resolve: list, now) -> None:  # noqa: ANN001
        """Read-only Backup Export: keeps three things apart. 'overdue' = the production server published nothing new although we could look;
        'sftp failed' = we cannot look (never reported as a production failure); 'lagging' = exports are waiting but are not being imported."""
        from ..services import export as exportsvc

        sid = src.id
        ev = exportsvc.evaluate(s, sid, cfg, now)
        st = s.get(ExportStatus, sid)
        app = cfg.application
        assert app is not None and app.type == "export_import"

        def raise_or_clear(event: str, active: bool, title: str, body: str) -> None:
            if active:
                alerts.append((event, title, body, sid))
            else:
                resolve.append(f"{event}:{sid}")

        raise_or_clear("export_overdue", ev.generation == "overdue", f"{cfg.name}: no new export was published",
                       f"The production server published nothing for more than {int(ev.expected_interval_hours * 1.5)}h although Backup Center could reach it. Its backup timers or the toolkit may have stopped.")
        raise_or_clear("export_generation_failed", ev.generation == "failed_reported", f"{cfg.name}: the production server reports that its backup failed",
                       f"Reported failure category: {ev.reported_failure}. This is what the server REPORTED in its status document; check `journalctl -u backup-export-*` on it.")
        down = st is not None and st.last_connect_ok is False and ev.connection == "failing"
        raise_or_clear("export_sftp_failed", down, f"{cfg.name}: Backup Center cannot reach the production server over SFTP",
                       f"{st.last_connect_error if st else ''}. This says nothing about whether the production server is generating backups.")
        raise_or_clear("export_hostkey_mismatch", ev.connection == "hostkey_mismatch", f"{cfg.name}: the SSH host key of the production server changed",
                       "Nothing was imported. Verify the change on the server (ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub) before approving the new key.")
        raise_or_clear("export_import_failed", ev.importing in ("lagging", "failing"), f"{cfg.name}: published exports are waiting to be imported",
                       f"{ev.pending} export(s) pending, {ev.failed} failed. Production is not affected; see the export catalog of this source.")
        pressure = bool((((st.health or {}).get("storage")) or {}).get("storage_pressure")) if st else False
        raise_or_clear("export_storage_pressure", pressure, f"{cfg.name}: the production server reports storage pressure",
                       "Its exports exceed max_export_bytes with nothing deletable under the retention guarantees: it defers new exports instead of deleting protected ones.")
        last = s.scalar(select(func.max(Snapshot.created_at)).where(Snapshot.source_id == sid))
        rpo = timedelta(hours=cfg.rpo_hours(self.settings.freshness_hours))
        raise_or_clear("export_rpo_exceeded", last is not None and (now - last) > rpo, f"{cfg.name}: the newest imported backup is older than its recovery point objective",
                       f"Newest imported data is from {last:%Y-%m-%d %H:%M} UTC." if last else "")

    def _external_heartbeat(self) -> None:
        """Dead-man's switch: ping an external monitor (BC_HEARTBEAT_URL) only while the scheduler and a worker are alive, so the
        monitor alerts when this host or the application stops. The URL is never logged."""
        url = self.settings.heartbeat_url
        if not url:
            return
        if not url.startswith("https://"):
            log.warning("external heartbeat ignored: BC_HEARTBEAT_URL must be an https URL")
            return
        with session_scope() as s:
            fresh = utcnow() - timedelta(minutes=10)
            ok = all(s.scalar(select(func.count()).select_from(Heartbeat).where(Heartbeat.component.like(f"{c}%"), Heartbeat.at > fresh)) for c in ("scheduler", "worker"))
        if not ok:
            log.warning("external heartbeat withheld: scheduler or worker heartbeat is stale")
            return
        try:
            import httpx

            httpx.get(url, timeout=10, follow_redirects=False).raise_for_status()
        except Exception as e:  # noqa: BLE001
            log.warning("external heartbeat failed: %s", type(e).__name__)

    def _maybe(self, s, source_id: str, kind: str, every: timedelta, params: dict, force_due: bool = False) -> None:  # noqa: ANN001
        last = s.scalar(select(func.max(Job.created_at)).where(Job.source_id == source_id, Job.kind == kind))
        if not force_due and last is not None and every and utcnow() - last < every:
            return
        if force_due and last is not None and utcnow() - last < timedelta(hours=6):
            return
        try:
            with s.begin_nested():
                jobsvc.enqueue(s, source_id, kind=kind, trigger="scheduled", params=params, delay_seconds=0)
        except jobsvc.ActiveJobExists:
            pass

    def _metadata_backup(self) -> None:
        """Daily encrypted backup of metadata.db (opt-in) and an alert when it is configured but stale or impossible."""
        from ..services import metadata_backup as mb

        st = self.settings
        if st.metadata_backup_dir is None:
            return
        try:
            if mb.due(st):
                side = mb.create(st)
                log.info("metadata backup %s (%d bytes)", side["file"], side["cipher_bytes"])
                if st.metadata_backup_offsite and (failed := mb.offsite_copy(st, side)):
                    raise RuntimeError(f"offsite copy of the metadata backup failed for: {', '.join(failed)}")
            state = mb.status(st)
            stale = not state["key_readable"] or state["age_hours"] is None or state["age_hours"] > 2 * st.metadata_backup_interval_hours
            reason = "the encryption key is not readable" if not state["key_readable"] else "no recent backup exists"
        except Exception as e:  # noqa: BLE001
            log.exception("metadata backup failed")
            stale, reason = True, f"{type(e).__name__}: {e}"
        if stale:
            notify.notify("metadata_backup_stale", "Metadata database backup is stale or failing", f"Users, sources and the audit log are not recoverable from a recent backup: {reason}.", dedup_key="metadata_backup")
        else:
            notify.resolve("metadata_backup")

    def _storage_alerts(self) -> None:
        st = self.settings
        try:
            u = shutil.disk_usage(st.verified_dir)
        except OSError:
            notify.notify("low_storage", "Backup storage unavailable", f"{st.verified_dir} is not accessible", dedup_key="low_storage:mount")
            return
        if u.free < max(st.min_free_bytes, u.total * st.min_free_percent / 100):
            notify.notify("low_storage", "Backup storage is nearly full", f"{u.free // 1024**2} MiB free of {u.total // 1024**2} MiB", dedup_key="low_storage:disk")
        else:
            notify.resolve("low_storage:disk")

    def _prune_heartbeats(self) -> None:
        cutoff = utcnow() - timedelta(days=1)
        with session_scope() as s:
            from ..models import AuthSession, LoginAttempt

            for sess in s.scalars(select(AuthSession).where(AuthSession.expires_at < utcnow())):
                s.delete(sess)
            for a in s.scalars(select(LoginAttempt).where(LoginAttempt.at < utcnow() - timedelta(days=2))):
                s.delete(a)
            for h in s.scalars(select(Heartbeat).where(Heartbeat.at < cutoff, Heartbeat.component.like("worker:%"))):
                s.delete(h)

    def _cleanup(self) -> None:
        """Remove staging trees of finished-failed jobs older than failed_staging_days (never the mirrors)."""
        st = self.settings
        cutoff = utcnow() - timedelta(days=st.failed_staging_days)
        if not st.staging_dir.is_dir():
            return
        with session_scope() as s:
            for srcdir in st.staging_dir.iterdir():
                if not srcdir.is_dir():
                    continue
                for jd in srcdir.iterdir():
                    if jd.name == "_mirror" or not jd.is_dir():
                        continue
                    job = s.get(Job, jd.name)
                    if job is None or (job.state not in ACTIVE_STATES and job.finished_at and job.finished_at < cutoff):
                        shutil.rmtree(jd, ignore_errors=True)
                        log.info("removed stale staging %s", jd)

    def run_forever(self) -> None:
        import time

        def handler(*_a):  # noqa: ANN002
            self.stop.set()

        signal.signal(signal.SIGTERM, handler)
        signal.signal(signal.SIGINT, handler)
        log.info("scheduler %s started", self.owner)
        while not self.stop.is_set():
            try:
                res = self.tick()
                if res["leader"] and time.monotonic() - self._last_maint > 300:
                    self._last_maint = time.monotonic()
                    self.maintenance()
            except Exception:  # noqa: BLE001
                log.exception("scheduler tick failed")
            self.stop.wait(10)
        self.release()


def main() -> None:
    from ..core.logging import setup_logging

    setup_logging("scheduler")
    Scheduler().run_forever()


if __name__ == "__main__":
    main()

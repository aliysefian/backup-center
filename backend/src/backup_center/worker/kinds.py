"""Non-backup job kinds. They share the queue, leases, events and cancellation of backup jobs."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

from sqlalchemy import select

from ..backup.pipeline import GUARANTEES, IntegrityFailure, PermanentFailure, TransientFailure  # noqa: F401
from ..backup.preflight import local_checks, read_password, source_checks
from ..core.db import session_scope
from ..core.paths import safe_join
from ..models import Job, RecoveryRequest, Snapshot, SnapshotFile, Verification
from ..models.base import utcnow
from ..providers.postgresql.local import list_archive
from ..providers.proc import CommandError
from ..providers.ssh.client import SSHClient
from ..recovery.restore_test import run_restore_test
from ..services import snapshots as snapsvc
from ..services.application import is_postgres_logical as appsvc_is_pg
from ..storage.restic import Restic
from ..verification.checksums import sha256_file
from .context import JobContext


def soften_empty_scope(checks: list[dict]) -> list[dict]:
    """A connection test proves connectivity and permissions. A PostgreSQL source with no approved database yet (a wizard that was not
    finished) is reported, but only a backup refuses to start without a scope."""
    for c in checks:
        if c["name"] == "databases in scope" and not c["ok"]:
            c["severity"] = "warning"
            c["detail"] = "no database approved yet: the connection works. Edit the source and approve at least one database before enabling backups"
    return checks


def run_connection_test(ctx: JobContext) -> str:
    ctx.set_state("PREFLIGHT")
    if ctx.cfg.ssh.mode == "read_only_export":
        return _export_connection_test(ctx)
    ssh = SSHClient(ctx.cfg.ssh, should_cancel=ctx.should_cancel)
    checks = soften_empty_scope([c.as_dict() for c in local_checks(ctx.settings, restore=True) + source_checks(ctx.cfg, ssh)])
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


def _export_connection_test(ctx: JobContext) -> str:
    """Read-only SFTP only: key, pinned host key, the export directory and the published status. No command is run on the production server."""
    from ..providers.export import manifest as mf
    from ..providers.export.sftp import AuthRejected, HostKeyMismatch, SftpClient
    from ..services import export as exportsvc

    cfg = ctx.cfg
    checks: list[dict] = [c.as_dict() for c in local_checks(ctx.settings, restore=True)]

    def add(name: str, ok: bool, detail: str, severity: str = "error") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail, "severity": severity})
        ctx.log("INFO" if ok else ("ERROR" if severity == "error" else "WARNING"), f"{name}: {detail}")

    add("connection mode", True, "read_only_export: SFTP only; no remote command is run, no sudo, no Docker, nothing is written")
    key_ok, kh_ok = Path(cfg.ssh.private_key_path).is_file(), Path(cfg.ssh.known_hosts_path).is_file()
    add("ssh private key", key_ok, cfg.ssh.private_key_path if key_ok else "missing")
    add("known_hosts (approved host key)", kh_ok, "present" if kh_ok else "no approved host key yet: scan and approve the server's host key first")
    err: BaseException | None = None
    if key_ok and kh_ok:
        client = SftpClient(cfg.ssh, ctx.should_cancel)
        try:
            entries = client.ls("/exports")
            add("sftp authentication and host key", True, f"{cfg.ssh.username}@{cfg.ssh.host}:{cfg.ssh.port} (host key matched known_hosts)")
            add("export directory", True, "/exports: " + (", ".join(sorted(e.name for e in entries if e.is_dir)) or "empty"))
            docs = exportsvc.fetch_status(client, cfg.application)  # type: ignore[arg-type]
            add("published status", bool(docs), f"{', '.join(sorted(docs))} read (what the server REPORTED, not live health)" if docs else "no status documents yet (the toolkit has not run `backup-export status`)", "warning")
            with session_scope() as s:
                exportsvc.store_status(s, cfg.id, docs)
        except HostKeyMismatch as e:
            err = e
            add("sftp authentication and host key", False, "the SSH host key does not match the approved one: SECURITY EVENT, not retried")
        except AuthRejected as e:
            err = e
            add("sftp authentication and host key", False, "the server rejected the export key. The host key is fine (it matched); the key was not accepted for the account. On the server check: the key in /etc/ssh/authorized_keys/backup-export is this server's public key (compare fingerprints), the from= address is the address the server SEES for Backup Center (not a Docker-internal one), the account is not excluded by AllowUsers/DenyUsers, and sshd was reloaded. The server's auth log says which (journalctl -u ssh)")
        except Exception as e:  # noqa: BLE001
            err = e
            add("sftp authentication and host key", False, f"{type(e).__name__}: {str(e)[:200]}")
    with session_scope() as s:
        exportsvc.record_connection(s, cfg.id, err) if (key_ok and kh_ok) else None
    _ = mf
    ok = all(c["ok"] or c["severity"] == "warning" for c in checks)
    ctx.put(result={"checks": checks, "ok": ok})
    with session_scope() as s:
        from ..models import Source

        src = s.get(Source, cfg.id)
        if src:
            src.health = "ok" if ok else ("unreachable" if err is not None else "degraded")
            src.health_detail = {"checks": checks}
            src.health_checked_at = utcnow()
    if not ok:
        raise PermanentFailure("connection test failed: " + "; ".join(f"{c['name']}: {c['detail']}" for c in checks if not c["ok"] and c["severity"] == "error"), "connection_test")
    return "COMPLETED"


def run_export_discovery(ctx: JobContext) -> str:
    """Read-only: lists the published exports of this source (catalog) and reads the producer's status documents. Imports nothing, deletes nothing."""
    from ..providers.export.sftp import SftpClient
    from ..services import export as exportsvc

    cfg = ctx.cfg
    app = exportsvc.export_app(cfg)
    if app is None:
        raise PermanentFailure("this source is not an export import source", "not_export")
    ctx.set_state("PREFLIGHT")
    client = SftpClient(cfg.ssh, ctx.should_cancel)
    result: dict = {}
    try:
        docs = exportsvc.fetch_status(client, app)
        with session_scope() as s:
            exportsvc.store_status(s, cfg.id, docs)
            if app.export_source_id:
                result["catalog"] = exportsvc.refresh_catalog(s, cfg.id, cfg, client)
            result["pending"] = exportsvc.pending_count(s, cfg.id)
            exportsvc.record_connection(s, cfg.id, None)
    except Exception as e:  # noqa: BLE001
        with session_scope() as s:
            exportsvc.record_connection(s, cfg.id, e)
        from ..providers.export.sftp import HostKeyMismatch

        if isinstance(e, HostKeyMismatch):
            raise PermanentFailure(str(e), "ssh_hostkey") from e
        raise TransientFailure(f"export discovery failed: {e}") from e
    result["status_documents"] = sorted(docs)
    if (result.get("catalog") or {}).get("new"):
        from ..monitoring import notify

        notify.notify("export_discovered", f"New export published: {cfg.name}", f"{result['catalog']['new']} completed export(s) found; {result['pending']} waiting to be imported.", source_id=cfg.id, dedup_key=f"export_discovered:{cfg.id}:{ctx.job_id}")
    ctx.put(result=result)
    ctx.log("INFO", f"discovery: {result}")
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


def run_app_discovery(ctx: JobContext) -> str:
    if ctx.cfg.ssh.mode != "ssh":
        raise PermanentFailure("application discovery runs remote commands and is not available in Read-only Export mode; the published inventory is read by the export discovery instead", "read_only_mode")
    """Read-only discovery of application installations on the host of this source. Nothing on the host is modified."""
    from ..providers.application.registry import get_provider

    ctx.set_state("PREFLIGHT")
    ssh = SSHClient(ctx.cfg.ssh, should_cancel=ctx.should_cancel)
    if ctx.cfg.application is not None and ctx.cfg.application.type == "postgresql_logical":
        return _pg_discovery(ctx, ssh)
    found = get_provider("gitlab").discover(ssh)
    for d in found:
        ctx.log("INFO", f"found {d['container']} ({d['edition']} {d['version'] or 'version unknown'}, {d['deployment_type']}, {d['state']})")
    if not found:
        ctx.log("WARNING", "no GitLab container found on this host: configure the installation manually")
    ctx.put(result={"provider": "gitlab", "host": ctx.cfg.ssh.host, "installations": found})
    return "COMPLETED"


def _pg_discovery(ctx: JobContext, ssh: SSHClient) -> str:
    """Database inventory of the PostgreSQL instance this source points at (read-only catalog queries over the configured account)."""
    from ..models import Job as JobRow
    from ..monitoring import notify
    from ..providers.application.registry import get_provider
    from ..services import infrastructure as infra

    found = get_provider("postgresql_logical").discover(ssh, {"cfg": ctx.cfg})
    inst, dbs = found[0]["instance"], found[0]["databases"]
    ctx.log("INFO", f"PostgreSQL {inst['server_version'].split(',')[0]}: {len(dbs)} accessible databases; account is {'a superuser' if inst['superuser'] else 'not a superuser'}")
    recorded: dict | None = None
    with session_scope() as s:
        job = s.get(JobRow, ctx.job_id)
        srv = infra.find_server(s, job.server_key if job else None)
        if srv is not None:
            recorded = infra.record_pg_discovery(s, srv.id, infra.instance_key_for(ctx.cfg.application), inst, dbs)
            srv_name = srv.name
    if recorded and recorded["new_unprotected"]:
        notify.notify("infra_new_unprotected_database", f"New unprotected PostgreSQL database(s) on {srv_name}", ", ".join(recorded["new_unprotected"][:20]), source_id=ctx.cfg.id,
                      dedup_key=f"infra_new_unprotected_database:{ctx.cfg.id}:{','.join(sorted(recorded['new_unprotected']))}")  # fmt: skip
    ctx.put(result={"provider": "postgresql_logical", "host": ctx.cfg.ssh.host, "instance": inst, "databases": dbs, "scope": found[0]["scope"], "inventory": recorded})
    return "COMPLETED"


def _pg_restore_verification(ctx: JobContext) -> str:
    """Level 4: restore each database dump into the isolated `restore-db` service (no route out, temporary database, always dropped) with
    `pg_restore --exit-on-error`. Verifies the databases only: roles, ownership and permissions (global objects) are NOT restored here, and the
    result is never reported as an instance restore."""
    from ..core.config import DatabaseConfig
    from ..models import Job as JobRow
    from ..monitoring import notify
    from ..providers.application.postgresql import sql as pgsql
    from ..recovery.restore_test import RestoreTestFailed, restore_db_ready

    app = ctx.cfg.application
    assert app is not None and appsvc_is_pg(app)
    with session_scope() as s:
        job = s.get(JobRow, ctx.job_id)
        assert job
        params = dict(job.params)
    snap = _snapshot(Job(params=params))
    manifest, sig_ok = snapsvc.load_manifest(ctx.settings, snap)
    if not sig_ok:
        raise IntegrityFailure("manifest signature invalid", "manifest_tampered")
    ok, detail = restore_db_ready(ctx.settings)
    if not ok:
        raise PermanentFailure(f"the isolated restore database is not reachable ({detail}); restore verification was NOT performed", "restore_db_unreachable")
    wanted = set(params.get("databases") or [])
    dbs = [d for d in manifest.get("databases", []) if d.get("state") == "backed_up" and (not wanted or d["name"] in wanted)]
    if not dbs:
        raise PermanentFailure("no database artifact matches the request", "empty_selection")
    results: list[dict] = []
    failures: list[str] = []
    with snapsvc.materialize(ctx.settings, snap, ["postgresql"], ctx.should_cancel) as base:
        for i, d in enumerate(dbs, 1):
            ctx.check_cancel()
            dump = base / "postgresql" / d["artifact"]
            if sha256_file(dump) != d["sha256"]:
                failures.append(f"{d['name']}: checksum mismatch")
                results.append({"database": d["name"], "status": "failed", "error": "checksum mismatch"})
                continue
            try:
                meta = list_archive(dump)
                dbcfg = DatabaseConfig(name=f"db{i:03d}", required_extensions=[e for e in (app.expected_extensions.get(d["name"], []) if app.type == "postgresql_logical" else [x for x in d.get("extensions", []) if x != "plpgsql"])])
                res = run_restore_test(ctx.settings, ctx.job_id, dbcfg, dump, meta, {}, should_cancel=ctx.should_cancel, log=ctx.log)
                res["database"] = d["name"]
                results.append(res)
            except RestoreTestFailed as e:
                results.append({**e.result, "database": d["name"]})
                failures.append(f"{d['name']}: {e}")
            except Exception as e:  # noqa: BLE001
                results.append({"database": d["name"], "status": "failed", "error": str(e)[:300]})
                failures.append(f"{d['name']}: {e}")
    all_dbs = [d for d in manifest.get("databases", []) if d.get("state") == "backed_up"]
    complete = not failures and len(dbs) == len(all_dbs)
    status = "failed" if failures else "passed"
    duration = round(sum(float(r.get("restore_duration_s") or 0) for r in results), 1)
    report = {"results": results, "scope": "databases", "restored_databases": [r["database"] for r in results if r.get("status") == "passed"], "global_objects_restored": False, "duration_s": duration,
              "note": "Databases were restored into an isolated PostgreSQL. Roles, ownership and permissions (global objects) were not part of this verification.", "complete": complete}  # fmt: skip
    with session_scope() as s:
        s.add(Verification(snapshot_id=snap.id, source_id=snap.source_id, job_id=ctx.job_id, kind="app_restore_test", status=status, finished_at=utcnow(), details=report))
        sn = s.get(Snapshot, snap.id)
        if sn:
            if failures:
                sn.verification_class = "VERIFICATION_FAILED"
            elif complete:
                sn.verification_class = "RESTORE_VERIFIED"
            sn.verification = {**sn.verification, "restore_test_status": status if (failures or complete) else "partial", "last_restore_test_at": utcnow().isoformat(), "last_restore_test_status": status, "restore_scope": "databases", "restored_databases": report["restored_databases"]}  # fmt: skip
    ctx.put(result=report, restore_status=status)
    if failures:
        notify.notify("app_restore_verification_failed", f"Restore verification failed: {ctx.cfg.name}", "; ".join(failures)[:600], source_id=snap.source_id, dedup_key=f"app_restore_verification_failed:{snap.id}")
        raise IntegrityFailure("restore verification failed: " + " | ".join(failures), "restore_failed")
    _ = pgsql
    return "COMPLETED"


def run_app_restore_test(ctx: JobContext) -> str:
    """Level 3 for application sources: restore into an isolated GitLab on the configured restore host and validate it."""
    from ..models import Source
    from ..providers.application.gitlab import restore_verify as rvmod
    from ..providers.application.gitlab.remote import backup_name

    ctx.set_state("RESTORE_TEST")
    from ..core.config import GitLabConfig

    app = ctx.cfg.application
    if app is not None and appsvc_is_pg(app):
        return _pg_restore_verification(ctx)
    if not isinstance(app, GitLabConfig) or app.restore_verification is None:
        raise PermanentFailure("restore verification is not configured for this source", "not_configured")
    rv = app.restore_verification
    with session_scope() as s:
        job = s.get(Job, ctx.job_id)
        assert job
        params = dict(job.params)
        host_src = s.get(Source, rv.host_source)
        host_cfg_raw = host_src.config if host_src else None
    if rv.host_source == ctx.cfg.id or host_cfg_raw is None:
        raise PermanentFailure("restore_verification.host_source must be another registered source (the isolated restore host)", "bad_restore_host")
    from ..core.config import SourceConfig

    host_cfg = SourceConfig.from_stored(host_cfg_raw)
    snap = _snapshot(Job(params=params))
    manifest, sig_ok = snapsvc.load_manifest(ctx.settings, snap)
    if not sig_ok:
        raise IntegrityFailure("manifest signature invalid", "manifest_tampered")
    if "application" not in manifest:
        raise PermanentFailure("this snapshot is not an application-aware backup", "not_application")
    prod = SSHClient(ctx.cfg.ssh, should_cancel=ctx.should_cancel)
    host = SSHClient(host_cfg.ssh, should_cancel=ctx.should_cancel)
    ctx.log("INFO", f"restore verification of snapshot {snap.id} on {host_cfg.ssh.host} (isolated: separate host and Docker engine, --network none)")
    report: dict = {}
    failure: str | None = None
    with snapsvc.materialize(ctx.settings, snap, ["gitlab"], ctx.should_cancel) as base:
        try:
            report = rvmod.run_restore_verification(
                job_id=ctx.job_id, app=app, rv=rv, prod_ssh_cfg=ctx.cfg.ssh, prod=prod, host_cfg=host_cfg.ssh, host=host, snapshot_application=manifest["application"],
                backup_name=backup_name(str(manifest.get("execution_id") or manifest.get("job_id"))), artifacts_dir=base / "gitlab",
                inventory=manifest.get("recovery_inventory") or {}, log=ctx.log, should_cancel=ctx.should_cancel,
            )  # fmt: skip
        except rvmod.RestoreFailed as e:
            report, failure = e.report, str(e)
    status = "failed" if failure else "passed"
    with session_scope() as s:
        s.add(Verification(snapshot_id=snap.id, source_id=snap.source_id, job_id=ctx.job_id, kind="app_restore_test", status=status, finished_at=utcnow(), details={**report, "error": failure}))
        sn = s.get(Snapshot, snap.id)
        if sn:
            sn.verification_class = "VERIFICATION_FAILED" if failure else "RESTORE_VERIFIED"
            sn.verification = {**sn.verification, "restore_test_status": status, "last_restore_test_at": utcnow().isoformat(), "last_restore_test_status": status}
    ctx.put(result=report, restore_status=status)
    if failure:
        from ..monitoring import notify

        notify.notify("app_restore_verification_failed", f"Restore verification failed: {ctx.cfg.name}", f"Snapshot {snap.id}: {failure[:600]}", source_id=snap.source_id, dedup_key=f"app_restore_verification_failed:{snap.id}")
        raise IntegrityFailure("restore verification failed: " + failure, "restore_failed")
    return "COMPLETED"


def run_restore_test_job(ctx: JobContext) -> str:
    if ctx.cfg.application is not None:
        raise PermanentFailure("use the application restore verification for application sources (POST /snapshots/{id}/application-restore-test)", "use_application_restore_test")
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


def run_source_preview(ctx: JobContext) -> str:
    """First-run coverage preview: what a backup of this source would capture, and what the configuration would silently miss.
    Read-only on the source (rsync --list-only, psql select 1); nothing is copied."""
    import re
    from collections import Counter

    from ..backup.expectations import evaluate
    from ..providers.postgresql.remote import RemotePostgres, major_from_num
    from ..providers.rsync import runner as rsync
    from ..recovery.restore_test import restore_db_ready

    ctx.set_state("PREFLIGHT")
    cfg = ctx.cfg
    if cfg.application is not None:
        return _application_preview(ctx)
    issues: list[dict] = []
    dirs: list[dict] = []
    for d in cfg.directories:
        ctx.check_cancel()
        entry: dict = {"name": d.name, "remote_path": d.remote_path, "required": d.required}
        try:
            inv = rsync.list_files(cfg.ssh, d, ctx.should_cancel)
            everything = rsync.list_files(cfg.ssh, d.model_copy(update={"excludes": []}), ctx.should_cancel) if d.excludes else inv
        except Exception as e:  # noqa: BLE001
            msg = f"{d.name}: cannot list {d.remote_path}: {e}"
            issues.append({"severity": "error" if d.required else "warning", "code": "directory_unreadable", "message": msg[:400]})
            dirs.append({**entry, "error": str(e)[:300]})
            continue
        top = Counter(p.split("/", 1)[0] for p in inv)
        size = sum(v[0] for v in inv.values())
        entry.update(files=len(inv), bytes=size, excluded_files=len(everything) - len(inv), excluded_bytes=sum(v[0] for v in everything.values()) - size,
                     top_level=[{"name": n, "files": c} for n, c in top.most_common(10)])
        if len(inv) == 0 and len(everything) > 0:
            issues.append({"severity": "error", "code": "excludes_remove_everything", "message": f"{d.name}: the exclude patterns remove all {len(everything)} files, so a backup would capture nothing"})
        for f in evaluate(d.name, d.expectations, inv, None):
            if f.code == "empty_source" and everything:
                continue  # already reported as excludes_remove_everything
            issues.append({"severity": "error" if f.suspect else "warning", "code": f.code, "message": f.message})
        dirs.append(entry)
    dbs: list[dict] = []
    pg = cfg.postgresql
    if pg and cfg.enabled_databases():
        if pg.mode == "tunnel":
            issues.append({"severity": "warning", "code": "postgresql_tunnel", "message": "PostgreSQL over a tunnel is only verified during a real backup"})
        else:
            ssh = SSHClient(cfg.ssh, should_cancel=ctx.should_cancel)
            rp = RemotePostgres(ssh, pg, read_password(cfg))
            try:
                num, version = rp.server_version()
                ok, detail = restore_db_ready(ctx.settings)
                m = re.search(r"PostgreSQL (\d+)", detail)
                if not ok:
                    issues.append({"severity": "warning", "code": "restore_db_unreachable", "message": f"restore-db is not reachable: {detail}"})
                elif m and int(m.group(1)) < major_from_num(num):
                    issues.append({"severity": "error", "code": "restore_db_too_old", "message": f"the restore server runs PostgreSQL {m.group(1)} but the source runs {major_from_num(num)}: restore tests of its dumps will fail"})
                for db in cfg.enabled_databases():
                    try:
                        rp.check_database(db.name)
                        dbs.append({"name": db.name, "reachable": True, "server": version})
                    except CommandError as e:
                        dbs.append({"name": db.name, "reachable": False, "error": str(e)[:200]})
                        issues.append({"severity": "error" if db.required else "warning", "code": "database_unreachable", "message": f"database {db.name}: {str(e)[:200]}"})
            except CommandError as e:
                issues.append({"severity": "error", "code": "postgresql_unreachable", "message": str(e)[:300]})
    ok = not any(i["severity"] == "error" for i in issues)
    ctx.put(result={"ok": ok, "revision": ctx.revision, "directories": dirs, "databases": dbs, "issues": issues})
    for i in issues:
        ctx.log("ERROR" if i["severity"] == "error" else "WARNING", f"preview {i['code']}: {i['message']}")
    return "COMPLETED"


def _application_preview(ctx: JobContext) -> str:
    """Read-only preview of an application source: provider preflight plus what discovery sees (version, backup path, dependencies / databases)."""
    from ..providers.application.registry import get_provider

    cfg = ctx.cfg
    ssh = SSHClient(cfg.ssh, should_cancel=ctx.should_cancel)
    provider = get_provider(cfg.application.type)  # type: ignore[union-attr]
    issues: list[dict] = []
    checks = provider.preflight(ssh, cfg, ctx.settings)
    for c in checks:
        if not c.ok:
            issues.append({"severity": c.severity, "code": "preflight", "message": f"{c.name}: {c.detail}"[:400]})
    if cfg.application.type == "postgresql_logical":  # type: ignore[union-attr]
        found = provider.discover(ssh, {"cfg": cfg}) if all(c.ok or c.severity == "warning" for c in checks) else []
        for f in found:
            for d in f["databases"]:
                if d["in_scope"] and d["backup_ready"] is False:
                    issues.append({"severity": "error", "code": "database_not_backup_ready", "message": f"{d['name']}: {'; '.join(d['problems'])}"[:400]})
            if f["scope"]["new_unprotected"]:
                issues.append({"severity": "warning", "code": "unprotected_databases", "message": "not backed up: " + ", ".join(f["scope"]["new_unprotected"][:10])})
    else:
        found = [d for d in provider.discover(ssh) if d["container"] == (getattr(cfg.application, "container", None) or d["container"])]
        for d in found:
            for dep in d["external_dependencies"]:
                if dep["coverage"] != "native":
                    issues.append({"severity": "warning", "code": f"dependency_{dep['coverage']}", "message": f"{dep['name']}: {dep['note']}"[:400]})
    ok = not any(i["severity"] == "error" for i in issues)
    ctx.put(result={"ok": ok, "revision": ctx.revision, "directories": [], "databases": [], "issues": issues, "application": found, "checks": [c.as_dict() for c in checks]})
    for i in issues:
        ctx.log("ERROR" if i["severity"] == "error" else "WARNING", f"preview {i['code']}: {i['message']}")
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
    "source_preview": run_source_preview,
    "app_discovery": run_app_discovery,
    "app_restore_test": run_app_restore_test,
}


def run_infra_discovery(ctx: JobContext) -> str:
    """Read-only Docker / Compose / PostgreSQL-candidate discovery for a registered server (nothing on the host is modified)."""
    from ..models import InfraDiscoveryRun, InfraServer
    from ..monitoring import notify
    from ..providers.infrastructure import docker as dk
    from ..services import infrastructure as infra

    ctx.set_state("PREFLIGHT")
    with session_scope() as s:
        job = s.get(Job, ctx.job_id)
        assert job
        server_id = str(job.params.get("server_id") or "")
        server = s.get(InfraServer, server_id)
        if server is None:
            raise PermanentFailure("unknown server", "unknown_server")
        run = InfraDiscoveryRun(server_id=server_id, job_id=ctx.job_id, kind="docker")
        s.add(run)
        s.flush()
        run_id, server_name = run.id, server.name
    ssh = SSHClient(ctx.cfg.ssh, should_cancel=ctx.should_cancel)
    try:
        inv = dk.collect(ssh)
        ctx.log("INFO", f"Docker {inv.docker.get('server_version')} on {server_name}: {len(inv.containers)} containers, {len(inv.volumes)} volumes, {len(inv.compose_projects)} compose projects")
        for w in inv.warnings:
            ctx.warn(w)
        probes = {c.name: dk.probe_postgres(ssh, c.name) for c in inv.containers if c.pg_signals and c.state == "running"}
        desired = infra.build_desired(inv, probes)
        with session_scope() as s:
            diff = infra.apply_inventory(s, server_id, desired)
            srv = s.get(InfraServer, server_id)
            assert srv
            srv.last_discovery_at, srv.last_discovery_status = utcnow(), "completed"
            srv.discovery = {**(srv.discovery or {}), "docker": inv.docker}
            r = s.get(InfraDiscoveryRun, run_id)
            assert r
            r.status, r.finished_at, r.summary = "completed", utcnow(), {"diff": diff, "docker": inv.docker, "warnings": inv.warnings}
    except Exception as e:
        with session_scope() as s:
            r = s.get(InfraDiscoveryRun, run_id)
            srv = s.get(InfraServer, server_id)
            if r:
                r.status, r.finished_at, r.error = "failed", utcnow(), str(e)[:1500]
            if srv:
                srv.last_discovery_status = "failed"
        notify.notify("infra_discovery_failed", f"Infrastructure discovery failed: {server_name}", str(e)[:600], source_id=ctx.cfg.id, dedup_key=f"infra_discovery_failed:{server_id}")
        raise
    notify.resolve(f"infra_discovery_failed:{server_id}")
    added_pg = [a for a in diff["added"] if a["kind"] == infra.KIND_PG]
    if added_pg:
        notify.notify("infra_new_postgres", f"New PostgreSQL instance discovered on {server_name}", ", ".join(a["name"] for a in added_pg), source_id=ctx.cfg.id, dedup_key=f"infra_new_postgres:{server_id}:{','.join(sorted(a['key'] for a in added_pg))}")
    changed = [*diff["image_changed"], *diff["mounts_changed"]]
    if changed:
        notify.notify("infra_compose_changed", f"Container configuration changed on {server_name}", "; ".join(f"{c['name']}" for c in changed)[:600], source_id=ctx.cfg.id, dedup_key=f"infra_compose_changed:{server_id}:{','.join(sorted(c['key'] for c in changed))}")
    ctx.put(result={"diff": diff["counts"], "docker": inv.docker})
    return "COMPLETED"


KINDS["infra_discovery"] = run_infra_discovery
KINDS["export_discovery"] = run_export_discovery

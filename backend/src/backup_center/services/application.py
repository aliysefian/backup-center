"""Read models for application-aware backups: recovery readiness (level 2), execution timeline and the application dashboard.

Everything here is derived from the signed manifest, the execution checkpoints and existing tables; nothing claims more than was
actually verified (a passed restore verification is the only thing that makes a backup RESTORE_VERIFIED).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..core.config import Settings, SourceConfig
from ..models import ApplicationExecution, Job, ReplicationJob, Snapshot, Source, StorageRepository, Verification
from ..models.base import utcnow
from . import snapshots as snapsvc

RESTORE_KIND = "app_restore_test"


def is_postgres_logical(app: object) -> bool:
    """A PostgreSQL logical backup: either generated centrally over SSH, or imported from a Read-only Export of one (same artifacts, same restore verification)."""
    t = getattr(app, "type", None)
    return t == "postgresql_logical" or (t == "export_import" and getattr(app, "export_provider", None) == "postgresql_logical")


def export_needs_ack(sensitive: set[str], resources: list[str]) -> bool:
    """True when an export selection includes secret-bearing files. An empty list or an empty entry means the whole snapshot."""
    if not sensitive:
        return False
    wanted = [r.strip("/") for r in resources]
    if not resources or any(w == "" for w in wanted):
        return True
    return any(sp == w or sp.startswith(w + "/") for sp in sensitive for w in wanted)


def _image_tag(app: dict[str, Any]) -> str | None:
    version, edition = app.get("backup_version") or app.get("version"), (app.get("edition") or "").lower()
    if not version or edition not in ("ce", "ee"):
        return None
    return f"gitlab/gitlab-{edition}:{str(version).split('-')[0]}-{edition}.0"


def latest_restore_verification(s: Session, snapshot_id: str) -> Verification | None:
    return s.scalars(select(Verification).where(Verification.snapshot_id == snapshot_id, Verification.kind == RESTORE_KIND).order_by(Verification.started_at.desc())).first()


def recovery_readiness(s: Session, st: Settings, snap: Snapshot) -> dict[str, Any]:
    """Level 2: can this backup be recovered with what is stored, and what must the administrator provide?"""
    try:
        manifest, sig_ok = snapsvc.load_manifest(st, snap)
    except FileNotFoundError:
        return {"snapshot_id": snap.id, "status": "unknown", "reason": "manifest missing on storage", "checks": [], "prerequisites": [], "instructions": []}
    if "application" not in manifest:
        return {"snapshot_id": snap.id, "status": "not_applicable", "reason": "not an application-aware backup", "checks": [], "prerequisites": [], "instructions": []}
    if manifest.get("provider") == "postgresql_logical":
        return _pg_readiness(s, snap, manifest, sig_ok)
    app = manifest["application"]
    cov = manifest.get("configuration_coverage") or {}
    items = cov.get("items") or {}
    deps = manifest.get("external_dependencies") or []
    skipped = manifest.get("skipped_components") or []
    ver = manifest.get("verification") or {}
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str, severity: str = "error") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail, "severity": severity})

    add("manifest signature", bool(sig_ok), "valid" if sig_ok else "INVALID: the manifest was modified or the signing key changed")
    add("artifact integrity (level 1)", bool(ver.get("checksum_passed") and ver.get("archive_valid")), "SHA-256 and archive structure verified" if ver.get("checksum_passed") and ver.get("archive_valid") else "not verified")
    add("application version and edition recorded", bool(app.get("version") and app.get("edition") not in (None, "unknown")), f"{app.get('edition')} {app.get('version')}" if app.get("version") else "unknown: the exact image to restore into cannot be determined")
    if cov.get("included", True):
        add("gitlab.rb in backup", bool(items.get("gitlab.rb")), "present" if items.get("gitlab.rb") else "missing")
        add("gitlab-secrets.json in backup", bool(items.get("gitlab-secrets.json")), "present" if items.get("gitlab-secrets.json") else "MISSING: stored secrets (CI variables, 2FA, runner tokens) cannot be decrypted after a restore")
        add("TLS certificates in backup", bool(items.get("ssl")), "present" if items.get("ssl") else "none found (not needed when TLS is terminated elsewhere)", "warning")
        add("SSH host keys in backup", bool(items.get("ssh_host_keys")), "present" if items.get("ssh_host_keys") else "none found: users will see a changed host key warning after a restore", "warning")
    else:
        add("configuration backup", False, "configuration capture is disabled for this source: gitlab.rb and gitlab-secrets.json are NOT in this backup")
    for d in deps:
        if d.get("coverage") == "native" or d.get("acknowledged"):
            continue
        add(f"external dependency: {d['name']}", False, f"{d.get('coverage')}: {d.get('note', '')}", "warning")
    if skipped:
        add("skipped components", False, "not part of this backup: " + ", ".join(skipped), "warning")
    rv = latest_restore_verification(s, snap.id)
    add("restore verification (level 3)", bool(rv and rv.status == "passed"),
        "passed" if rv and rv.status == "passed" else ("FAILED: see the verification report" if rv else "not performed: this backup is not proven restorable"), "warning" if not rv else "error")
    errors = [c for c in checks if not c["ok"] and c["severity"] == "error"]
    warnings = [c for c in checks if not c["ok"] and c["severity"] == "warning"]
    status = "not_ready" if errors else ("ready_with_gaps" if warnings else "ready")
    name = _backup_name(manifest)
    tag = _image_tag(app)
    prerequisites = [
        f"A GitLab {str(app.get('edition') or '').upper()} instance of exactly version {app.get('version') or '(see backup_information.yml inside the archive)'}: {tag or 'unknown image tag'}. GitLab refuses to restore into a different version or edition.",
        "A fresh installation (or one whose data you accept losing) with enough disk space for the extracted backup.",
        "gitlab-secrets.json (and gitlab.rb) from the configuration archive, put in place BEFORE the restore.",
        *[f"{d['name']}: {d.get('note', '')}" for d in deps if d.get("coverage") != "native" and not d.get("acknowledged")],
        *manifest.get("recovery_requirements", [])[2:],
    ]
    instructions = [
        {"title": "1. Prepare the target", "commands": [f"docker pull {tag}" if tag else "# install the exact GitLab version and edition recorded above"]},
        {"title": "2. Restore the configuration (from gitlab-config.tar)", "commands": ["# extract gitlab.rb and gitlab-secrets.json into the config volume (e.g. /srv/gitlab/config)", "# do this before the first start so GitLab does not generate new secrets"]},
        {"title": "3. Put the archive in the backup directory", "commands": [f"cp gitlab-backup.tar /srv/gitlab/data/backups/{name}_gitlab_backup.tar", f"docker exec -it <container> chown git:git /var/opt/gitlab/backups/{name}_gitlab_backup.tar"]},
        {"title": "4. Stop the services that use the database and restore", "commands": ["docker exec -it <container> gitlab-ctl stop puma", "docker exec -it <container> gitlab-ctl stop sidekiq", f"docker exec -it <container> gitlab-backup restore BACKUP={name}"]},
        {"title": "5. Reconfigure, restart and check", "commands": ["docker exec -it <container> gitlab-ctl reconfigure", "docker exec -it <container> gitlab-ctl restart", "docker exec -it <container> gitlab-rake gitlab:check SANITIZE=true", "docker exec -it <container> gitlab-rake gitlab:doctor:secrets"]},
    ]
    return {
        "snapshot_id": snap.id, "status": status, "application": app, "consistency_class": snap.consistency_class, "verification_class": snap.verification_class,
        "checks": checks, "prerequisites": prerequisites, "instructions": instructions, "backup_name": name,
        "restore_verification": ({"status": rv.status, "at": (rv.finished_at or rv.started_at).isoformat(), "duration_s": (rv.details or {}).get("duration_s")} if rv else None),
        "source": "Steps follow GitLab's documented restore procedure (restore_gitlab, same version and edition, secrets restored first). Verify against the documentation of the exact version before a real recovery.",
    }  # fmt: skip


def _pg_readiness(s: Session, snap: Snapshot, manifest: dict[str, Any], sig_ok: bool) -> dict[str, Any]:
    """Level 3 for PostgreSQL logical backups: can the stored artifacts recreate the databases, and what must the operator provide?"""
    pgm = manifest.get("postgresql") or {}
    dbs = manifest.get("databases") or []
    glob = manifest.get("global_objects") or {}
    scope = manifest.get("scope") or {}
    ver = manifest.get("verification") or {}
    checks: list[dict[str, Any]] = []

    def add(name: str, ok: bool, detail: str, severity: str = "error") -> None:
        checks.append({"name": name, "ok": ok, "detail": detail, "severity": severity})

    ok_dbs = [d for d in dbs if d.get("state") == "backed_up"]
    bad_dbs = [d for d in dbs if d.get("state") != "backed_up"]
    add("manifest signature", bool(sig_ok), "valid" if sig_ok else "INVALID: the manifest was modified or the signing key changed")
    add("artifact integrity (level 1)", bool(ver.get("checksum_passed") and ver.get("archive_valid")), "SHA-256 and pg_restore --list verified" if ver.get("checksum_passed") and ver.get("archive_valid") else "not verified")
    add("PostgreSQL version recorded", bool(pgm.get("server_version")), pgm.get("server_version") or "unknown: the compatible server version cannot be determined")
    add("databases backed up", bool(ok_dbs) and not bad_dbs, f"{len(ok_dbs)} of {len(dbs)}" + (f"; failed: {', '.join(d['name'] for d in bad_dbs)}" if bad_dbs else ""))
    add("global objects (roles, memberships, tablespaces)", bool(glob.get("included")), "included" if glob.get("included") else "NOT included: ownership and permissions cannot be restored without recreating the roles by other means", "warning")
    if scope.get("new_unprotected"):
        add("databases outside the backup scope", False, ", ".join(scope["new_unprotected"][:10]), "warning")
    exts = sorted({e for d in ok_dbs for e in d.get("extensions") or [] if e != "plpgsql"})
    if exts:
        add("extensions required on the target", False, ", ".join(exts) + ": they must be installed on the target server before pg_restore", "warning")
    add("point-in-time recovery", False, "not available: a logical backup restores the state at the time of each dump", "warning")
    rv = latest_restore_verification(s, snap.id)
    add("restore verification (level 4)", bool(rv and rv.status == "passed"), "passed" if rv and rv.status == "passed" else ("FAILED: see the verification report" if rv else "not performed: this backup is not proven restorable"), "warning" if not rv else "error")
    errors = [c for c in checks if not c["ok"] and c["severity"] == "error"]
    warnings = [c for c in checks if not c["ok"] and c["severity"] == "warning"]
    major = str(pgm.get("server_version") or "").split(" ")[1].split(".")[0] if len(str(pgm.get("server_version") or "").split(" ")) > 1 else "N"
    cmds = [
        {"title": "1. Prepare the target (never the production database)", "commands": [f"# PostgreSQL {major} or newer, with these extensions available: {', '.join(exts) or '(none beyond plpgsql)'}", "# an EMPTY instance, or one whose databases you are prepared to overwrite"]},
        {"title": "2. Recreate the global objects (roles first)", "commands": ["psql -U postgres -X -d postgres -f postgresql/globals.sql   # tablespace directories must exist; errors for roles that already exist are harmless"] if glob.get("included") else ["# no globals artifact: create the roles named in instance.json before restoring"]},
        {"title": "3. Restore every database", "commands": [f"createdb -U postgres -T template0 -E {d.get('encoding') or 'UTF8'} --lc-collate={d.get('collate') or 'C'} --lc-ctype={d.get('ctype') or 'C'} -O {d.get('owner') or 'postgres'} <{d['name']}>\npg_restore -U postgres --exit-on-error -d <{d['name']}> postgresql/{d['artifact']}" for d in ok_dbs]},
        {"title": "4. Check", "commands": ["# compare table counts with the source, run the application's migrations/checks, and keep the dumps until the check passed", "# a database name with special characters must be passed as -d \"dbname='<escaped name>'\" (see manifest)"]},
    ]
    return {
        "snapshot_id": snap.id, "status": "not_ready" if errors else ("ready_with_gaps" if warnings else "ready"), "application": manifest.get("application"), "consistency_class": snap.consistency_class,
        "verification_class": snap.verification_class, "checks": checks, "backup_name": None,
        "prerequisites": [*(manifest.get("recovery_requirements") or []), *[f"{c['name']}: {c['detail']}" for c in warnings if c["name"].startswith("databases outside")]],
        "instructions": cmds, "restore_verification": ({"status": rv.status, "at": (rv.finished_at or rv.started_at).isoformat(), "duration_s": (rv.details or {}).get("duration_s")} if rv else None),
        "source": "Logical backup: restores each database as it was when its dump started. There is no point-in-time recovery, and databases were not dumped atomically with each other. Verify the procedure against the documentation of your PostgreSQL version.",
    }  # fmt: skip


def _backup_name(manifest: dict[str, Any]) -> str:
    from ..providers.application.gitlab.remote import backup_name

    return backup_name(str(manifest.get("execution_id") or manifest.get("job_id") or ""))


def execution_detail(s: Session, job_id: str) -> dict[str, Any] | None:
    ex = s.get(ApplicationExecution, job_id)
    if ex is None:
        return None
    from ..providers.application.stages import STAGES

    stages = []
    for name in STAGES:
        rec = (ex.stages or {}).get(name) or {}
        stages.append({
            "name": name, "status": rec.get("status", "pending"), "attempts": rec.get("attempts", 0), "reused": bool(rec.get("reused")), "reuse_count": rec.get("reuse_count", 0),
            "duration_s": rec.get("duration_s"), "started_at": rec.get("started_at"), "finished_at": rec.get("finished_at"),
            "retry_reason": rec.get("last_retry_reason"), "error": rec.get("error"),
        })  # fmt: skip
    rem = ex.remote or {}
    info = ex.info or {}
    components = _components(ex)
    return {
        "execution_id": ex.id, "job_id": ex.job_id, "source_id": ex.source_id, "provider": ex.provider, "status": ex.status, "stages": stages,
        "remote": {"generation_runs": rem.get("generation_runs", 0), "exit_code": rem.get("exit_code"), "launched_at": rem.get("launched_at"), "finished_at": rem.get("finished_at"),
                   "quiesce_active": bool(rem.get("quiesce_active")), "state": _remote_state(ex)},
        "artifacts": [{"name": a["name"], "kind": a["kind"], "size": a["size"], "sha256": a["sha256"], "sensitive": bool((a.get("meta") or {}).get("sensitive"))} for a in ex.artifacts or []],
        "application": {k: info.get(k) for k in ("version", "edition", "image", "deployment_type")},
        "remote_cleaned": ex.remote_cleaned, "components": components,
    }  # fmt: skip


def _components(ex: ApplicationExecution) -> list[dict[str, Any]]:
    """Per-database state of a PostgreSQL execution (generation, transfer, failure), so a partial run is visible and a retry can be explained."""
    pg = (ex.info or {}).get("pg") or {}
    if not pg:
        return []
    transferred = ((ex.stages or {}).get("transfer") or {}).get("detail", {}).get("files", {})
    failed = (ex.info or {}).get("failed_artifacts") or {}
    out = []
    items = [("globals", pg.get("globals") or {})] if (pg.get("globals") or {}).get("enabled") else []
    items += [(n, d) for n, d in (pg.get("databases") or {}).items()]
    for name, d in items:
        f = d.get("file")
        out.append({
            "name": name, "kind": "globals" if name == "globals" and d is pg.get("globals") else "database", "generation": d.get("state"), "db_size_bytes": d.get("db_size_bytes"), "dump_bytes": d.get("dump_bytes"),
            "transfer": "failed" if f in failed else ("completed" if f in transferred else ("pending" if d.get("state") == "generated" else "n/a")), "error": d.get("error") or failed.get(f),
            "pg_dump_runs": ((ex.remote or {}).get(d.get("tag", "")) or {}).get("runs", 0),
        })  # fmt: skip
    return out


def _remote_state(ex: ApplicationExecution) -> str:
    gen = (ex.stages or {}).get("generate") or {}
    if gen.get("status") == "completed":
        return "reused" if gen.get("reused") else "finished"
    if gen.get("status") == "running":
        return "running"
    if gen.get("status") == "failed":
        return "unknown" if (gen.get("error") or {}).get("code") == "remote_state_unknown" else "failed"
    return "not_started"


def overview(s: Session, st: Settings) -> list[dict[str, Any]]:
    from ..storage.layout import StorageError, check_storage

    now = utcnow()
    try:
        storage = {"ok": True, **{k: v for k, v in check_storage(st, writer=False).items() if k in ("free", "total")}}
    except StorageError as e:
        storage = {"ok": False, "error": str(e)[:200]}
    out: list[dict[str, Any]] = []
    for src in s.scalars(select(Source).order_by(Source.name)):
        cfg = SourceConfig.from_stored(src.config)
        if cfg.application is None:
            continue
        snaps = s.scalars(select(Snapshot).where(Snapshot.source_id == src.id, Snapshot.status != "expired").order_by(Snapshot.created_at.desc())).all()
        last = snaps[0] if snaps else None
        verified = next((x for x in snaps if x.verification_class in ("STRUCTURE_VERIFIED", "RESTORE_VERIFIED")), None)
        restore_verified = next((x for x in snaps if x.verification_class == "RESTORE_VERIFIED"), None)
        rpo = cfg.rpo_hours(st.freshness_hours)
        age = (now - last.created_at).total_seconds() if last else None
        jobs = s.scalars(select(Job).where(Job.source_id == src.id, Job.kind == "backup").order_by(Job.created_at.desc()).limit(30)).all()
        execs = {e.job_id: e for e in s.scalars(select(ApplicationExecution).where(ApplicationExecution.job_id.in_([j.id for j in jobs])))} if jobs else {}
        trend = [{"job_id": j.id, "at": (j.finished_at or j.created_at).isoformat(), "state": j.state,
                  "duration_s": round((j.finished_at - j.started_at).total_seconds(), 1) if j.finished_at and j.started_at else None, "retries": j.retry_count} for j in reversed(jobs[:14])]  # fmt: skip
        retried = sum(1 for j in jobs if j.retry_count > 0 or any((r or {}).get("attempts", 0) > 1 for r in (execs[j.id].stages or {}).values()) if j.id in execs)
        active = next((j for j in jobs if j.state not in ("COMPLETED", "COMPLETED_WITH_WARNINGS", "FAILED", "CANCELLED", "QUARANTINED")), None)
        deps: list[dict[str, Any]] = []
        readiness = "unknown"
        if last:
            try:
                manifest, _ = snapsvc.load_manifest(st, last)
                deps = [d for d in manifest.get("external_dependencies") or [] if d.get("coverage") != "native" and not d.get("acknowledged")]
                readiness = recovery_readiness(s, st, last)["status"]
            except FileNotFoundError:
                readiness = "unknown"
        repos = [r for r in s.scalars(select(StorageRepository).where(StorageRepository.enabled.is_(True))) if (r.assignments or {}).get(src.id)]
        offsite: list[dict[str, Any]] = []
        for r in repos:
            rj = s.scalars(select(ReplicationJob).where(ReplicationJob.repository_id == r.id, ReplicationJob.snapshot_id == last.id)).first() if last else None
            offsite.append({"repository": r.name, "state": rj.state if rj else "not_queued", "error": rj.error if rj else None})
        rv = latest_restore_verification(s, last.id) if last else None
        out.append({
            "source_id": src.id, "name": src.name, "enabled": src.enabled, "provider": cfg.application.type, "deployment": getattr(cfg.application, "deployment", None),
            "application": (last.application if last else None), "consistency_class": last.consistency_class if last else None, "verification_class": last.verification_class if last else None,
            "last_native_backup": {"snapshot_id": last.id, "at": last.created_at.isoformat(), "size": last.logical_size} if last else None,
            "last_verified_backup": {"snapshot_id": verified.id, "at": verified.created_at.isoformat(), "class": verified.verification_class} if verified else None,
            "last_restore_verified": {"snapshot_id": restore_verified.id, "at": restore_verified.created_at.isoformat()} if restore_verified else None,
            "last_restore_verification": {"status": rv.status, "at": (rv.finished_at or rv.started_at).isoformat(), "duration_s": (rv.details or {}).get("duration_s")} if rv else None,
            "backup_age_seconds": age, "rpo_hours": rpo, "rpo_met": age is not None and age < rpo * 3600,
            "recovery_point_age_seconds": age, "restore_readiness": readiness, "missing_dependencies": deps,
            "local_storage": storage, "offsite": offsite, "duration_trend": trend, "retry_frequency": {"runs": len(jobs), "with_retries": retried},
            "active": {"job_id": active.id, "state": active.state} if active else None, "next_run_at": src.next_run_at.isoformat() if src.next_run_at and cfg.schedule.enabled else None,
        })  # fmt: skip
    return out


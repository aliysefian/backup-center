"""backup-center CLI. Every command uses the same services and persistent job queue as the web UI."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Annotated

import typer
from sqlalchemy import select

from ..core.config import SourceConfig, get_settings, load_config_file
from ..core.db import session_scope
from ..models import TERMINAL_STATES, Job, JobEvent, Snapshot, Source
from ..services import jobs as jobsvc

app = typer.Typer(help="Backup Center command line", no_args_is_help=True, add_completion=False)
jobs_app = typer.Typer(help="Inspect jobs", no_args_is_help=True)
snap_app = typer.Typer(help="Inspect snapshots", no_args_is_help=True)
repo_app = typer.Typer(help="Repository maintenance", no_args_is_help=True)
config_app = typer.Typer(help="Configuration", no_args_is_help=True)
admin_app = typer.Typer(help="Administration", no_args_is_help=True)
app.add_typer(jobs_app, name="jobs")
app.add_typer(snap_app, name="snapshots")
app.add_typer(repo_app, name="repository")
app.add_typer(config_app, name="config")
quarantine_app = typer.Typer(help="Quarantined (failed-verification) backup artifacts", no_args_is_help=True)
app.add_typer(admin_app, name="admin")
app.add_typer(quarantine_app, name="quarantine")


def _echo_json(obj) -> None:  # noqa: ANN001
    typer.echo(json.dumps(obj, indent=2, default=str))


def _sources(source: str | None) -> list[str]:
    with session_scope() as s:
        ids = [x.id for x in s.scalars(select(Source).where(Source.enabled.is_(True)))]
    if source:
        if source not in ids:
            typer.secho(f"unknown or disabled source '{source}'", fg="red", err=True)
            raise typer.Exit(2)
        return [source]
    return ids


def _follow(job_id: str, timeout: int) -> int:
    cursor, t0 = 0, time.monotonic()
    while True:
        with session_scope() as s:
            evs = s.scalars(select(JobEvent).where(JobEvent.job_id == job_id, JobEvent.id > cursor, JobEvent.kind != "progress").order_by(JobEvent.id)).all()
            job = s.get(Job, job_id)
            assert job
            state, err = job.state, job.error
        for e in evs:
            cursor = e.id
            typer.echo(f"{e.ts:%H:%M:%S} {e.level:7} {e.message}")
        if state in TERMINAL_STATES:
            colour = "green" if state == "COMPLETED" else ("yellow" if state == "COMPLETED_WITH_WARNINGS" else "red")
            typer.secho(f"job {job_id}: {state}", fg=colour)
            if err:
                typer.secho(f"  error: {err.get('message')}", fg="red")
            return 0 if state in ("COMPLETED", "COMPLETED_WITH_WARNINGS") else 1
        if time.monotonic() - t0 > timeout:
            typer.secho(f"timed out waiting; job {job_id} is still {state} (it keeps running)", fg="yellow")
            return 3
        time.sleep(1)


def _enqueue_and_follow(source_id: str, kind: str, params: dict, wait: bool, inline: bool, timeout: int) -> int:
    try:
        with session_scope() as s:
            job = jobsvc.enqueue(s, source_id, kind=kind, trigger="cli", params=params, requested_by="cli")
            jid = job.id
    except jobsvc.ActiveJobExists as e:
        typer.secho(f"{source_id}: a job is already active ({e.job_id}, {e.state})", fg="red", err=True)
        return 4
    typer.echo(f"enqueued {kind} job {jid} for {source_id}")
    if inline:
        from ..worker.runner import Worker

        Worker().run_one()
    if not wait:
        return 0
    return _follow(jid, timeout)


@app.command()
def preflight(source: Annotated[str | None, typer.Option(help="source id (default: all)")] = None, local_only: bool = False) -> None:
    """Check storage, tools and (unless --local-only) SSH/database/directory access for every source."""
    from ..backup.preflight import local_checks, source_checks
    from ..providers.ssh.client import SSHClient

    st = get_settings()
    bad = 0
    checks = [("local", c) for c in local_checks(st)]
    if not local_only:
        for sid in _sources(source):
            with session_scope() as s:
                cfg = SourceConfig.from_stored(s.get(Source, sid).config)  # type: ignore[union-attr]
            checks += [(sid, c) for c in source_checks(cfg, SSHClient(cfg.ssh))]
    for scope, c in checks:
        mark = "OK  " if c.ok else ("WARN" if c.severity == "warning" else "FAIL")
        typer.secho(f"[{mark}] {scope}: {c.name} - {c.detail}", fg="green" if c.ok else ("yellow" if c.severity == "warning" else "red"))
        bad += (not c.ok) and c.severity == "error"
    raise typer.Exit(1 if bad else 0)


@app.command()
def run(source: Annotated[str | None, typer.Option(help="source id (default: all enabled)")] = None, wait: bool = True, inline: bool = False, timeout: int = 6 * 3600) -> None:
    """Run a backup now. The job is queued and executed by the worker (or in-process with --inline)."""
    rc = 0
    for sid in _sources(source):
        rc = max(rc, _enqueue_and_follow(sid, "backup", {}, wait, inline, timeout))
    raise typer.Exit(rc)


@app.command()
def status() -> None:
    """Protection status per source and component heartbeats."""
    from ..models import Heartbeat
    from ..models.base import utcnow

    now = utcnow()
    with session_scope() as s:
        for src in s.scalars(select(Source)):
            last = s.scalars(select(Snapshot).where(Snapshot.source_id == src.id, Snapshot.status != "expired").order_by(Snapshot.created_at.desc())).first()
            active = s.scalars(select(Job).where(Job.source_id == src.id, Job.state.not_in(TERMINAL_STATES))).first()
            age = f"{(now - last.created_at).total_seconds() / 3600:.1f}h ago" if last else "never"
            typer.echo(f"{src.id:20} enabled={src.enabled!s:5} last verified: {age:12} restore test: {(last.verification.get('restore_test_status') if last else '-')!s:12} next: {src.next_run_at or '-'} active: {active.state if active else '-'}")
        for h in s.scalars(select(Heartbeat)):
            typer.echo(f"heartbeat {h.component}: {(now - h.at).total_seconds():.0f}s ago")


@jobs_app.command("list")
def jobs_list(limit: int = 20, state: str | None = None, source: str | None = None) -> None:
    with session_scope() as s:
        q = select(Job).order_by(Job.created_at.desc()).limit(limit)
        if state:
            q = q.where(Job.state == state.upper())
        if source:
            q = q.where(Job.source_id == source)
        for j in s.scalars(q):
            typer.echo(f"{j.id}  {j.created_at:%Y-%m-%d %H:%M}  {j.source_id:16} {j.kind:16} {j.state:24} {j.trigger:10} integrity={j.integrity_status} restore={j.restore_status}")


@jobs_app.command("show")
def jobs_show(job_id: str) -> None:
    with session_scope() as s:
        j = s.get(Job, job_id)
        if not j:
            raise typer.Exit(2)
        _echo_json({"id": j.id, "state": j.state, "error": j.error, "warnings": j.warnings, "result": j.result, "stage_durations": j.stage_durations})


@snap_app.command("list")
def snapshots_list(source: str | None = None, limit: int = 30) -> None:
    with session_scope() as s:
        q = select(Snapshot).where(Snapshot.status != "expired").order_by(Snapshot.created_at.desc()).limit(limit)
        if source:
            q = q.where(Snapshot.source_id == source)
        for x in s.scalars(q):
            typer.echo(f"{x.id}  {x.created_at:%Y-%m-%d %H:%M}  {x.source_id:16} {x.status:24} {x.logical_size:>14} B  files={x.file_count} {'PINNED' if x.pinned else ''} {x.verified_path}")


def _by_id(snapshot_id: str) -> list[Snapshot]:
    with session_scope() as s:
        snap = s.get(Snapshot, snapshot_id)
        if snap is None or snap.status == "expired":
            return []
        s.expunge(snap)
        return [snap]


def _latest(source: str | None) -> list[Snapshot]:
    with session_scope() as s:
        out = []
        for sid in _sources(source):
            snap = s.scalars(select(Snapshot).where(Snapshot.source_id == sid, Snapshot.status != "expired").order_by(Snapshot.created_at.desc())).first()
            if snap:
                s.expunge(snap)
                out.append(snap)
        return out


@app.command()
def verify(latest: bool = typer.Option(False, "--latest"), snapshot: str | None = None, source: str | None = None, wait: bool = True, inline: bool = False) -> None:
    """Re-verify SHA-256 of every file in a snapshot against its signed manifest."""
    snaps = _latest(source) if latest else (_by_id(snapshot) if snapshot else [])
    if not snaps:
        typer.secho("no snapshot selected (use --latest or --snapshot)", fg="red", err=True)
        raise typer.Exit(2)
    rc = max(_enqueue_and_follow(x.source_id, "verify", {"snapshot_id": x.id}, wait, inline, 6 * 3600) for x in snaps)
    raise typer.Exit(rc)


@app.command("restore-test")
def restore_test(latest: bool = typer.Option(False, "--latest"), snapshot: str | None = None, source: str | None = None, wait: bool = True, inline: bool = False) -> None:
    """Restore a snapshot's databases into the isolated restore-db and validate them."""
    snaps = _latest(source) if latest else (_by_id(snapshot) if snapshot else [])
    if not snaps:
        typer.secho("no snapshot selected", fg="red", err=True)
        raise typer.Exit(2)
    rc = max(_enqueue_and_follow(x.source_id, "restore_test", {"snapshot_id": x.id}, wait, inline, 6 * 3600) for x in snaps)
    raise typer.Exit(rc)


@repo_app.command("check")
def repository_check(source: str | None = None, level: str = typer.Option("metadata", help="metadata | sampled | full"), wait: bool = True, inline: bool = False) -> None:
    rc = 0
    for sid in _sources(source):
        rc = max(rc, _enqueue_and_follow(sid, "repository_check", {"level": level, "subset": "10%"}, wait, inline, 24 * 3600))
    raise typer.Exit(rc)


@app.command()
def retention(dry_run: bool = typer.Option(False, "--dry-run"), apply: bool = typer.Option(False, "--apply"), source: str | None = None, wait: bool = True, inline: bool = False) -> None:
    """Preview (--dry-run) or apply (--apply) retention. Exactly one of the two is required."""
    from ..services.retention import preview

    if dry_run == apply:
        typer.secho("specify exactly one of --dry-run / --apply", fg="red", err=True)
        raise typer.Exit(2)
    st = get_settings()
    rc = 0
    for sid in _sources(source):
        if dry_run:
            pv = preview(st, sid)
            typer.echo(f"{sid}: keep {len(pv['keep'])}, remove {len(pv['remove'])}, reclaim (logical) {pv['reclaim_logical_bytes']} bytes" + (f"  [BLOCKED: {pv['blocked_reason']}]" if pv["blocked"] else ""))
            for r in pv["remove"]:
                typer.echo(f"   would remove {r['id']} {r['created_at']} {r['logical_size']} B")
        else:
            rc = max(rc, _enqueue_and_follow(sid, "retention", {"prune": True}, wait, inline, 6 * 3600))
    raise typer.Exit(rc)


@config_app.command("validate")
def config_validate(file: Annotated[Path | None, typer.Argument()] = None) -> None:
    """Validate a YAML configuration file (default: BC_CONFIG_FILE)."""
    path = file or get_settings().config_file
    try:
        fc = load_config_file(path)
    except Exception as e:  # noqa: BLE001
        typer.secho(f"INVALID: {e}", fg="red", err=True)
        raise typer.Exit(1) from e
    missing = []
    for src in fc.sources:
        for label, p in (("private key", src.ssh.private_key_path), ("known_hosts", src.ssh.known_hosts_path)):
            if not Path(p).exists():
                missing.append(f"{src.id}: {label} {p} not found (checked on this host)")
    typer.secho(f"OK: {len(fc.sources)} source(s) valid", fg="green")
    for m in missing:
        typer.secho(f"warning: {m}", fg="yellow")


@config_app.command("import")
def config_import(file: Annotated[Path | None, typer.Argument()] = None, overwrite: bool = False) -> None:
    """Import sources from YAML into the metadata database (existing sources are kept unless --overwrite)."""
    from ..services.sources import import_yaml

    with session_scope() as s:
        ids = import_yaml(s, file or get_settings().config_file, "cli", overwrite=overwrite)
    typer.echo(f"imported/updated: {', '.join(ids) or 'none'}")


@admin_app.command("create-user")
def create_user(username: str, role: str = "admin", password: str | None = typer.Option(None, prompt=True, hide_input=True, confirmation_prompt=True)) -> None:
    from ..models import User
    from ..security import auth

    if role not in auth.ROLES or not password or len(password) < 12:
        typer.secho("role must be viewer|operator|admin and password >= 12 chars", fg="red", err=True)
        raise typer.Exit(2)
    with session_scope() as s:
        if s.scalars(select(User).where(User.username == username)).first():
            typer.secho("user exists", fg="red", err=True)
            raise typer.Exit(1)
        s.add(User(username=username, password_hash=auth.hash_password(password), role=role))
    typer.echo("created")


def _quarantine_entries() -> list[tuple[Path, float, int]]:
    from ..storage.layout import dir_size

    st = get_settings()
    out = []
    if st.quarantine_dir.is_dir():
        for src in sorted(p for p in st.quarantine_dir.iterdir() if p.is_dir()):
            for job in sorted(p for p in src.iterdir() if p.is_dir()):
                age_days = (time.time() - job.stat().st_mtime) / 86400
                out.append((job, age_days, dir_size(job).physical))
    return out


@quarantine_app.command("list")
def quarantine_list() -> None:
    """List quarantined job artifacts (they are never published and never deleted automatically)."""
    for p, age, size in _quarantine_entries():
        reason = ""
        f = p / "FAILURE.json"
        if f.exists():
            reason = json.loads(f.read_text()).get("code", "")
        typer.echo(f"{p.parent.name}/{p.name}  age={age:.1f}d  size={size}  reason={reason}")


@quarantine_app.command("purge")
def quarantine_purge(older_than_days: int = typer.Option(30, help="only entries older than this"), yes: bool = typer.Option(False, "--yes", help="do not ask")) -> None:
    """Delete quarantined artifacts older than N days (audited). Only touches the quarantine directory."""
    import shutil

    from ..core.paths import is_within
    from ..models import AuditLog

    st = get_settings()
    victims = [(p, a, s) for p, a, s in _quarantine_entries() if a >= older_than_days and is_within(st.quarantine_dir, p)]
    if not victims:
        typer.echo("nothing to purge")
        return
    for p, a, s in victims:
        typer.echo(f"purge {p.parent.name}/{p.name} ({a:.1f}d, {s} bytes)")
    if not yes and not typer.confirm("delete these?"):
        raise typer.Exit(1)
    for p, a, s in victims:
        shutil.rmtree(p)
        with session_scope() as sess:
            sess.add(AuditLog(actor="cli", action="quarantine.purge", target=f"{p.parent.name}/{p.name}", detail={"age_days": round(a, 1), "bytes": s}))
    typer.echo(f"purged {len(victims)} entr{'y' if len(victims) == 1 else 'ies'}")


@admin_app.command("clear-alerts")
def clear_alerts() -> None:
    """Forget notification de-duplication state (alerts will notify again if the condition persists)."""
    from ..models import AlertState

    with session_scope() as s:
        n = 0
        for a in s.scalars(select(AlertState)):
            s.delete(a)
            n += 1
    typer.echo(f"cleared {n} alert state record(s)")


@admin_app.command("rebuild-index")
def rebuild_index() -> None:
    """Rebuild the snapshot index from the signed manifests under verified/ (disaster recovery of metadata.db)."""
    from ..services.bootstrap import rebuild_snapshot_index

    res = rebuild_snapshot_index(get_settings())
    typer.echo(json.dumps(res, indent=2))
    raise typer.Exit(1 if res["rejected"] else 0)


@admin_app.command("backup-metadata")
def backup_metadata() -> None:
    """Take an encrypted online backup of metadata.db now (needs BC_METADATA_BACKUP_DIR)."""
    from ..services import metadata_backup as mb

    try:
        side = mb.create(get_settings())
    except mb.MetadataBackupError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    typer.echo(json.dumps(side, indent=2))


@admin_app.command("restore-metadata")
def restore_metadata(source: Path = typer.Option(..., "--from", help="a metadata-*.bcmeta file"), dest: Path = typer.Option(..., "--to", help="a NEW path; existing files are never overwritten")) -> None:
    """Decrypt and verify a metadata backup into a new file (never touches the live database)."""
    from ..services import metadata_backup as mb

    try:
        res = mb.restore(get_settings(), source, dest)
    except mb.MetadataBackupError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    typer.echo(json.dumps(res, indent=2))


@admin_app.command("restore-secrets")
def restore_secrets(source: Path = typer.Option(..., "--from", help="a secrets-*.bcsec file"), dest: Path = typer.Option(..., "--to", help="a NEW directory; existing ones are never touched")) -> None:
    """Decrypt the secrets archive (uploaded SSH keys, notification and offsite credentials) into a new directory."""
    from ..services import metadata_backup as mb

    try:
        res = mb.restore_secrets(get_settings(), source, dest)
    except mb.MetadataBackupError as e:
        typer.echo(f"error: {e}", err=True)
        raise typer.Exit(1) from e
    typer.echo(json.dumps(res, indent=2))


@admin_app.command("metadata-status")
def metadata_status() -> None:
    """Show metadata backup age and escrow readiness."""
    from ..services import metadata_backup as mb

    typer.echo(json.dumps(mb.status(get_settings()), indent=2))


@admin_app.command("init")
def init() -> None:
    """Idempotent initialisation (used by the compose `init` service): storage layout, migrations, first admin, seed config."""
    from ..services import bootstrap
    from ..services.sources import import_yaml

    st = get_settings()
    for n in bootstrap.prepare_storage(st):
        typer.secho(n, fg="yellow")
    bootstrap.run_migrations(st)  # (the data dir is writable by definition; markers are checked at the end)
    f = bootstrap.ensure_admin(st)
    if f:
        typer.secho(f"initial administrator created; credentials written to {f} (mode 0600) on the host under BACKUP_ROOT/data", fg="green")
    if st.config_file.exists():
        with session_scope() as s:
            ids = import_yaml(s, st.config_file, "init", overwrite=False)
        typer.echo(f"seeded sources from {st.config_file}: {', '.join(ids) or 'none new'}")
    from ..storage.layout import StorageError, check_storage

    try:
        check_storage(st, check_space=False)  # low free space must not stop the stack from starting (it alerts instead)
    except StorageError as e:
        typer.secho(f"storage not ready: {e}\nRun ./infrastructure/scripts/init-storage.sh on the host (and make sure the disk is mounted).", fg="red", err=True)
        raise typer.Exit(1) from e
    typer.echo("init complete")


@app.command()
def healthcheck(component: str = typer.Argument(..., help="worker | scheduler"), max_age: int = 120) -> None:
    """Container health check: succeeds if the component's heartbeat is recent."""
    from ..models import Heartbeat
    from ..models.base import utcnow

    with session_scope() as s:
        rows = s.scalars(select(Heartbeat).where(Heartbeat.component.like(f"{component}%"))).all()
    age = min(((utcnow() - h.at).total_seconds() for h in rows), default=None)
    if age is None or age > max_age:
        typer.echo(f"{component}: unhealthy (heartbeat age {age})", err=True)
        raise typer.Exit(1)
    typer.echo(f"{component}: ok ({age:.0f}s)")


@app.command()
def worker() -> None:
    """Run the worker process."""
    from ..worker.runner import main

    main()


@app.command()
def scheduler() -> None:
    """Run the scheduler process."""
    from ..scheduler.service import main

    main()


@app.command()
def serve(host: str = "0.0.0.0", port: int = 8000) -> None:  # noqa: S104
    """Run the API (uvicorn)."""
    import uvicorn

    uvicorn.run("backup_center.api.app:app", host=host, port=port, proxy_headers=True, forwarded_allow_ips="*", log_config=None)


if __name__ == "__main__":
    app()

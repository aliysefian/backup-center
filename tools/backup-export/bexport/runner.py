"""Orchestration of one export: lock, preflight, generate in private staging, optional encryption, manifest, atomic publication, state."""

from __future__ import annotations

import fcntl
import logging
import os
import shutil
import time
from contextlib import contextmanager
from pathlib import Path

from . import VERSION, publish, retention, state
from . import manifest as mf
from .config import Config, FileSource, GitlabInstance, PgInstance
from .providers import Ctx, Result
from .util import ExportError, new_export_id, now, run

log = logging.getLogger("backup-export")


def locate(cfg: Config, source_id: str) -> tuple[str, PgInstance | GitlabInstance | FileSource]:
    for p in cfg.postgresql:
        if p.id == source_id:
            return "postgresql_logical", p
    for g in cfg.gitlab:
        if g.id == source_id:
            return "gitlab", g
    for f in cfg.files:
        if f.id == source_id:
            return "files", f
    raise ExportError("unknown_source", f"{source_id!r} is not configured")


PROVIDER_DIR = {"postgresql_logical": "postgresql", "gitlab": "gitlab", "files": "files"}


@contextmanager
def _flock(path: Path, *, wait: float = 0.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    end = time.monotonic() + wait
    try:
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= end:
                    os.close(fd)
                    raise ExportError("busy", f"another run holds {path.name}", transient=True) from None
                time.sleep(2)
        yield
    finally:
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)
        except OSError:
            pass


@contextmanager
def _slot(cfg: Config, wait: float):
    """At most `max_concurrent_backups` generations at once on this server (default 1)."""
    end = time.monotonic() + wait
    while True:
        for i in range(cfg.limits.max_concurrent_backups):
            try:
                with _flock(cfg.state_dir / "locks" / f"slot-{i}.lock"):
                    yield
                    return
            except ExportError as e:
                if e.category != "busy":
                    raise
        if time.monotonic() >= end:
            raise ExportError("busy", "all backup slots are in use", transient=True)
        time.sleep(3)


def preflight(cfg: Config) -> dict:
    cfg.staging_dir.mkdir(parents=True, exist_ok=True)
    cfg.export_dir.mkdir(parents=True, exist_ok=True)
    du = shutil.disk_usage(cfg.staging_dir)
    free_pct = du.free * 100 / du.total
    if free_pct < cfg.limits.min_free_disk_percent:
        raise ExportError("low_disk", f"only {free_pct:.0f}% free (limit {cfg.limits.min_free_disk_percent}%)")
    staged = sum(retention.dir_size(d) for d in cfg.staging_dir.iterdir() if d.is_dir())
    if staged > cfg.limits.max_staging_bytes:
        raise ExportError("staging_full", "private staging exceeds max_staging_bytes")
    r = retention.apply(cfg, dry_run=True)
    if r["storage_pressure"]:
        raise ExportError("storage_pressure", "protected exports alone exceed max_export_bytes: nothing is deleted below the retention guarantees, generation is deferred")
    return {"free_percent": round(free_pct, 1)}


def _encrypt(cfg: Config, ctx: Ctx, res: Result) -> dict:
    if not cfg.encryption.enabled:
        return {"enabled": False}
    if not shutil.which("age"):
        raise ExportError("encryption_unavailable", "encryption is enabled but the `age` binary is not installed (fail closed: nothing is published unencrypted)")
    for a in res.artifacts:
        out = a.path.with_name(a.path.name + ".age")
        args = ["age"] + [x for r in cfg.encryption.age_recipients for x in ("-r", r)] + ["-o", str(out), str(a.path)]
        rc, _, err = run(args, timeout=max(60.0, ctx.remaining()))
        if rc != 0 or not out.is_file() or out.stat().st_size == 0:
            out.unlink(missing_ok=True)
            raise ExportError("encryption_failed", "age failed: " + err[-150:])
        a.path.unlink()
        a.path, a.name, a.encrypted = out, a.name + ".age", True
    return {"enabled": True, "tool": "age", "recipients": len(cfg.encryption.age_recipients), "structure_verified_before_encryption": True,
            "note": "Backup Center can verify ciphertext integrity only; archive structure and restore need the recovery private key."}  # fmt: skip


def run_source(cfg: Config, source_id: str, *, wait_for_slot: float = 1800.0) -> str:
    """Returns the export id. Raises ExportError (state is recorded either way)."""
    provider, src = locate(cfg, source_id)
    if not getattr(src, "enabled", True):
        raise ExportError("disabled", f"{source_id} is disabled in the local configuration")
    started = now()
    state.update(cfg.state_dir, source_id, last_start=started.isoformat(), last_status="running")
    export_id = new_export_id()
    staging: Path | None = None
    try:
        with _flock(cfg.state_dir / "locks" / f"source-{source_id}.lock"):
            with _slot(cfg, wait_for_slot):
                disk = preflight(cfg)
                deadline = time.monotonic() + cfg.limits.max_execution_minutes * 60
                staging = publish.new_staging(cfg.staging_dir, export_id)
                ctx = Ctx(cfg, export_id, staging, deadline, log)
                if provider == "postgresql_logical":
                    from .providers import postgresql

                    res = postgresql.generate_instance(ctx, src)  # type: ignore[arg-type]
                elif provider == "gitlab":
                    from .providers import gitlab

                    res = gitlab.generate_instance(ctx, src)
                else:
                    from .providers import files

                    res = files.generate_source(ctx, src)  # type: ignore[arg-type]
                enc = _encrypt(cfg, ctx, res)
                completed = now()
                m = mf.build(export_id=export_id, server_id=cfg.server_id, source_id=source_id, provider=provider, started=started, completed=completed, consistency=res.consistency,
                             artifacts=res.artifacts, metadata={**res.metadata, "toolkit_version": VERSION, "disk_free_percent_at_start": disk["free_percent"]}, warnings=res.warnings, verification=res.verification, encryption=enc)  # fmt: skip
                publish.publish(staging, cfg.export_dir, PROVIDER_DIR[provider], source_id, export_id, m)
                staging = None
        state.update(cfg.state_dir, source_id, last_status="success", last_success={"export_id": export_id, "at": completed.isoformat(), "bytes": sum(a["size_bytes"] for a in m["artifacts"])}, last_error=None)
        log.info("published %s/%s", source_id, export_id)
        return export_id
    except ExportError as e:
        state.update(cfg.state_dir, source_id, last_status="failed", last_failure={"category": e.category, "at": now().isoformat()}, last_error=str(e)[:300])
        log.error("%s failed: %s: %s", source_id, e.category, e)
        raise
    except Exception as e:
        state.update(cfg.state_dir, source_id, last_status="failed", last_failure={"category": "internal", "at": now().isoformat()}, last_error=type(e).__name__)
        log.exception("%s failed", source_id)
        raise ExportError("internal", f"{type(e).__name__}: {e}") from e
    finally:
        if staging is not None:
            publish.discard(staging)

"""The backup execution pipeline (state machine stages). Scheduled, manual and CLI jobs all run through here."""

from __future__ import annotations

import json
import re
import shlex
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from sqlalchemy import func, select

from ..core.config import DirectoryConfig, SourceConfig
from ..core.db import session_scope
from ..core.paths import find_escaping_symlinks
from ..models import Job, JobResource, Snapshot, SnapshotFile
from ..models.base import new_id
from ..providers.docker.remote import ContainerInfo, RemoteDocker, bind_mounts, volume_mounts
from ..providers.postgresql.local import list_archive
from ..providers.postgresql.remote import RemotePostgres, ssh_tunnel, tunnel_dump
from ..providers.proc import CommandError
from ..providers.proc import run as run_cmd
from ..providers.rsync import runner as rsync
from ..providers.ssh import ops as sshops
from ..providers.ssh.client import SSHClient, ssh_failure_kind
from ..recovery.restore_test import RestoreTestFailed, run_restore_test
from ..storage.layout import StorageError, atomic_publish, dir_size, hardlink_copy, verified_rel_path
from ..storage.restic import Restic
from ..verification import manifest as mf
from ..verification.archives import verify_archive
from ..verification.checksums import compare_inventories, sha256_file, walk_files
from ..worker.context import JobContext
from . import expectations
from .expectations import Finding
from .preflight import blocking, local_checks, read_password, source_checks

GUARANTEES = {
    "best_effort": (
        "Best-effort live copy: databases are dumped with pg_dump (each database is internally consistent but the databases are "
        "dumped one after another, so they are NOT mutually consistent), and files are copied while the application may still write "
        "to them. Files that changed during the copy are flagged as unstable and are not reported as verified."
    ),
    "write_freeze": (
        "Application writes were frozen by the administrator-configured hook for the duration of the dump and transfer window (released as soon as all data was captured). "
        "The success of the hook is trusted, not verified by Backup Center."
    ),
    "filesystem_snapshot": (
        "An administrator-configured snapshot hook was executed before the transfer. File consistency depends on that hook; "
        "databases are still dumped with pg_dump (not mutually consistent across databases)."
    ),
}


def demo_fault(ctx: JobContext, name: str) -> bool:
    """Controlled failure injection for the demo environment ONLY (BC_DEMO_MODE=true). One-shot."""
    if not ctx.settings.demo_mode:
        return False
    f = ctx.settings.data_dir / "demo_fault"
    if f.exists() and f.read_text().strip() == name:
        f.unlink()
        ctx.log("WARNING", f"DEMO fault injected: {name}")
        return True
    return False


def _flip_byte(path: Path) -> None:
    with path.open("r+b") as fh:
        fh.seek(path.stat().st_size // 2)
        b = fh.read(1)
        fh.seek(-1, 1)
        fh.write(bytes([b[0] ^ 0xFF]))


class PermanentFailure(Exception):
    """Non-retryable failure (configuration, missing required resource, ...)."""

    def __init__(self, msg: str, code: str = "failed"):
        super().__init__(msg)
        self.code = code


class IntegrityFailure(PermanentFailure):
    """Data failed verification: artifacts are quarantined and never published."""

    def __init__(self, msg: str, code: str = "integrity"):
        super().__init__(msg, code)


class TransientFailure(Exception):
    pass


@dataclass
class DumpInfo:
    name: str
    kind: str  # database | globals | volume | dockerconfig
    remote_name: str
    size: int = 0
    source_sha: str = ""
    local: Path | None = None
    local_sha: str = ""
    meta: dict[str, Any] = field(default_factory=dict)
    server_version: str = ""
    tool_version: str = ""
    started: str = ""
    finished: str = ""
    subdir: str = "databases"  # directory inside the job payload


@dataclass
class DirInfo:
    cfg: DirectoryConfig
    source_inv: dict[str, tuple[int, str]] = field(default_factory=dict)
    source_sha: dict[str, str] = field(default_factory=dict)
    unstable: set[str] = field(default_factory=set)
    mirror: Path | None = None
    stats: dict[str, Any] = field(default_factory=dict)
    local_sha: dict[str, str] = field(default_factory=dict)


@dataclass
class Run:
    ctx: JobContext
    ssh: SSHClient
    job_dir: Path
    mirror_root: Path
    remote_dir: str
    password: str | None
    dumps: list[DumpInfo] = field(default_factory=list)
    dirs: dict[str, DirInfo] = field(default_factory=dict)
    files: list[dict[str, Any]] = field(default_factory=list)
    restore_results: list[dict] = field(default_factory=list)
    frozen: bool = False
    snapshot_hook: bool = False
    tunnel_used: bool = False
    docker: RemoteDocker | None = None
    containers: dict[str, ContainerInfo] = field(default_factory=dict)
    docker_paused: list[str] = field(default_factory=list)
    docker_stopped: list[str] = field(default_factory=list)
    expectation_findings: list[Finding] = field(default_factory=list)
    # application-aware backups (providers/application/runner.py) fill these before calling stage_commit; classic runs leave them unset
    guarantees: str | None = None
    consistency_label: str | None = None
    consistency_class: str | None = None
    verification_class: str | None = None
    manifest_extra: dict[str, Any] | None = None
    verification_extra: dict[str, Any] | None = None
    application: dict[str, Any] | None = None
    snapshot_time: datetime | None = None  # the time of the DATA when it differs from the job start (an imported export: when the producer finished it)


def _cfg_dir(cfg: SourceConfig, name: str) -> DirectoryConfig:
    return next(d for d in cfg.directories if d.name == name)


# ----------------------------------------------------------------------------------------------------------
def execute_backup(ctx: JobContext) -> str:
    """Returns the terminal state (COMPLETED | COMPLETED_WITH_WARNINGS). Raises on failure."""
    s, cfg = ctx.settings, ctx.cfg
    if cfg.application is not None:
        from ..providers.application.runner import execute_application_backup  # local import: the runner imports this module

        return execute_application_backup(ctx)
    ssh = SSHClient(cfg.ssh, should_cancel=ctx.should_cancel)
    job_dir = s.staging_dir / cfg.id / ctx.job_id
    run = Run(
        ctx=ctx, ssh=ssh, job_dir=job_dir, mirror_root=s.staging_dir / cfg.id / "_mirror",
        remote_dir=sshops.remote_job_dir(cfg.ssh.remote_tmp_dir, ctx.job_id), password=None,
    )  # fmt: skip
    try:
        stage_preflight(run)
        stage_prepare(run)
        stage_database_backup(run)
        stage_docker_backup(run)
        stage_file_transfer(run)
        _release_hooks(run)  # the consistency window ends once all data has been captured
        stage_expectations(run)
        stage_checksum(run)
        stage_archive(run)
        stage_restore(run)
        return stage_commit(run)
    finally:
        _cleanup_remote(run)


def _release_hooks(run: Run) -> None:
    """Unfreeze / release snapshot. Idempotent; also called from the failure path."""
    ctx = run.ctx
    cfg = ctx.cfg.consistency
    run.ssh.should_cancel = None
    _release_containers(run)
    if run.frozen:
        run.frozen = False
        if cfg.unfreeze_command:
            r = run.ssh.exec(cfg.unfreeze_command, timeout=120, check=False)
            ctx.log("INFO" if r.ok else "ERROR", "unfreeze hook executed" if r.ok else f"UNFREEZE HOOK FAILED (exit {r.returncode}): {r.tail(300)}")
            if not r.ok:
                ctx.warn("the unfreeze hook failed: production writes may still be frozen - check immediately")
    if run.snapshot_hook:
        run.snapshot_hook = False
        if cfg.snapshot_release_command:
            r = run.ssh.exec(cfg.snapshot_release_command, timeout=120, check=False)
            ctx.log("INFO" if r.ok else "ERROR", "snapshot release hook executed" if r.ok else f"snapshot release failed: {r.tail(300)}")


def _release_containers(run: Run) -> None:
    """Resume / restart containers paused or stopped for a consistent copy. Idempotent; also runs on the failure path."""
    if run.docker is None:
        return
    for action, names in (("unpause", run.docker_paused), ("start", run.docker_stopped)):
        pending, names[:] = list(names), []
        for name in reversed(pending):
            try:
                run.docker.control(action, name)
                run.ctx.log("INFO", f"docker {action} {name}")
            except CommandError as e:
                run.ctx.log("ERROR", f"docker {action} {name} FAILED: {e}")
                run.ctx.warn(f"container {name} could not be resumed ({action} failed): check production immediately")


def _cleanup_remote(run: Run) -> None:
    ctx = run.ctx
    try:
        _release_hooks(run)
        run.ssh.should_cancel = None
        sshops.remove_remote_dir(run.ssh, run.remote_dir)
    except Exception as e:  # noqa: BLE001
        ctx.log("WARNING", f"remote cleanup incomplete: {type(e).__name__}: {e}")


# ----------------------------------------------------------------------------------------------- PREFLIGHT
def stage_preflight(run: Run) -> None:
    ctx = run.ctx
    ctx.set_state("PREFLIGHT")
    with session_scope() as s:
        last = s.scalar(select(Snapshot.logical_size).where(Snapshot.source_id == ctx.cfg.id).order_by(Snapshot.created_at.desc()))
    need = int((last or 0) * 1.25)
    if demo_fault(ctx, "low_disk"):
        need = 10**18
    checks = local_checks(ctx.settings, need_bytes=need, restore=bool(ctx.cfg.verification.database_restore_test))
    for c in checks:
        ctx.log("INFO" if c.ok else "ERROR", f"preflight {c.name}: {c.detail}")
    if bad := blocking(checks):
        raise PermanentFailure("; ".join(f"{c.name}: {c.detail}" for c in bad), "preflight_local")
    run.password = read_password(ctx.cfg)
    sc = source_checks(ctx.cfg, run.ssh)
    for c in sc:
        ctx.log("INFO" if c.ok else ("ERROR" if c.severity == "error" else "WARNING"), f"preflight {c.name}: {c.detail}")
    for c in sc:
        if not c.ok and c.severity == "warning":
            ctx.warn(f"preflight {c.name}: {c.detail}")
    if bad := blocking(sc):
        ssh_bad = [c for c in bad if c.name.startswith("ssh authentication")]
        if ssh_bad:
            kind = ssh_failure_kind(ssh_bad[0].detail)
            if kind == "network":
                raise TransientFailure(f"production server unreachable: {ssh_bad[0].detail}")
            raise PermanentFailure(ssh_bad[0].detail, "ssh_" + kind)
        raise PermanentFailure("; ".join(f"{c.name}: {c.detail}" for c in bad), "preflight_source")


# ----------------------------------------------------------------------------------------- SOURCE_PREPARATION
def stage_prepare(run: Run) -> None:
    ctx, cfg = run.ctx, run.ctx.cfg
    ctx.set_state("SOURCE_PREPARATION")
    run.job_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    (run.job_dir / "databases").mkdir(exist_ok=True)
    run.mirror_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    sshops.make_remote_dir(run.ssh, run.remote_dir)
    if cfg.postgresql:
        for db in cfg.enabled_databases():
            ctx.declare_resource("database", db.name, db.required)
        if cfg.postgresql.backup_globals and cfg.enabled_databases():
            ctx.declare_resource("globals", "globals", False)
    if cfg.docker:
        _prepare_docker(run)
    for d in cfg.directories:
        ctx.declare_resource("directory", d.name, d.required)
    c = cfg.consistency
    if c.mode == "write_freeze":
        ctx.log("WARNING", "executing configured write-freeze hook on production")
        run.frozen = True  # set first: a half-applied freeze must still be undone by the cleanup path
        run.ssh.exec(c.freeze_command, timeout=300)
    elif c.mode == "filesystem_snapshot":
        ctx.log("INFO", "executing configured snapshot hook on production")
        run.snapshot_hook = True
        run.ssh.exec(c.snapshot_command, timeout=600)
    ctx.log("INFO", f"consistency mode: {c.mode}")


def _safe_name(s: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]", "_", s).strip("._-")[:50] or "x"


def _docker_volumes(run: Run) -> list[str]:
    dc = run.ctx.cfg.docker
    assert dc
    vols = list(dc.volumes)
    if dc.include_volumes:
        for info in run.containers.values():
            vols += [v for v in volume_mounts(info) if v not in vols]
    return vols


def _prepare_docker(run: Run) -> None:
    """Inspect the selected containers, declare their volumes/config as resources and turn bind mounts into directories."""
    ctx, cfg = run.ctx, run.ctx.cfg
    dc = cfg.docker
    assert dc
    (run.job_dir / "docker").mkdir(exist_ok=True)
    run.docker = RemoteDocker(run.ssh, dc)
    for name in dc.containers:
        run.containers[name] = run.docker.inspect(name)
    for vol in _docker_volumes(run):
        ctx.declare_resource("volume", vol, vol in dc.volumes)
    if dc.include_config and dc.containers:
        ctx.declare_resource("dockerconfig", "containers", True)
    if dc.compose_files:
        ctx.declare_resource("dockerconfig", "compose", True)
    if dc.include_bind_mounts:
        known = {d.remote_path.rstrip("/") for d in cfg.directories}
        added: list[DirectoryConfig] = []
        for cname, info in run.containers.items():
            for m in bind_mounts(info, dc.exclude_bind_paths):
                src = m["source"]
                if src in known:
                    continue
                if not run.ssh.exec_shell(f"test -d {shlex.quote(src)}", check=False, timeout=30).ok:
                    ctx.log("INFO", f"bind mount {src} ({cname}) is not a directory: skipped")
                    continue
                known.add(src)
                added.append(DirectoryConfig(name=f"bind-{_safe_name(cname)}-{_safe_name(src.rsplit('/', 1)[-1])}"[:63], remote_path=src, required=False))
                ctx.log("INFO", f"bind mount {src} ({cname}) -> directory resource {added[-1].name}")
        names = {d.name for d in cfg.directories}
        for d in added:
            if d.name in names:
                d.name = f"{d.name[:55]}-{len(names)}"
            names.add(d.name)
        cfg.directories = [*cfg.directories, *added]


# ------------------------------------------------------------------------------------------- DOCKER_BACKUP
def stage_docker_backup(run: Run) -> None:
    ctx, cfg = run.ctx, run.ctx.cfg
    dc = cfg.docker
    if not dc or run.docker is None:
        return
    rd = run.docker
    if dc.consistency != "none":
        ctx.log("WARNING", f"{dc.consistency} containers on production for a consistent copy: {', '.join(dc.containers)}")
        for name in dc.containers:
            info = run.containers[name]
            if dc.consistency == "pause" and info.running and not info.paused:
                run.docker_paused.append(name)  # recorded first: a half-applied pause must still be undone
                rd.control("pause", name)
            elif dc.consistency == "stop" and info.running:
                run.docker_stopped.append(name)
                rd.control("stop", name)
    items: list[tuple[str, str, str, bool]] = []  # kind, name, remote file, required
    for vol in _docker_volumes(run):
        items.append(("volume", vol, f"volume-{vol}.tar", vol in dc.volumes))
    if dc.include_config and dc.containers:
        items.append(("dockerconfig", "containers", "containers-inspect.json", True))
    if dc.compose_files:
        items.append(("dockerconfig", "compose", "compose-files.tar", True))
    for kind, name, fname, required in items:
        ctx.check_cancel()
        dump = DumpInfo(name, kind, fname, subdir="docker", started=ctx.now().isoformat())
        ctx.update_resource(kind, name, status="running")
        remote_file = f"{run.remote_dir}/{fname}"
        ctx.log("INFO", f"archiving docker {kind} {name} ...")
        try:
            if kind == "volume":
                if not rd.volume_exists(name):
                    raise CommandError(f"docker volume {name} does not exist")
                rd.tar_volume(name, remote_file)
            elif name == "containers":
                rd.save_inspect(dc.containers, remote_file)
            else:
                rd.tar_files(dc.compose_files, remote_file)
            dump.size = sshops.remote_sizes(run.ssh, run.remote_dir, [fname]).get(fname, 0)
            if dump.size <= 0:
                raise CommandError(f"archive of {kind} {name} is empty")
            dump.source_sha = sshops.remote_sha256(run.ssh, run.remote_dir, [fname]).get(fname, "")
            if not dump.source_sha:
                raise CommandError(f"could not checksum archive of {kind} {name} on the source")
        except CommandError as e:
            if required:
                raise
            ctx.warn(f"optional resource {kind} {name} failed: {e}")
            ctx.update_resource(kind, name, status="failed", transfer="failed", sha256="failed", details={"error": str(e)[:500]})
            continue
        dump.finished = ctx.now().isoformat()
        run.dumps.append(dump)
        ctx.update_resource(kind, name, bytes_total=dump.size, details={"source_size": dump.size})
        ctx.log("INFO", f"docker {kind} {name}: {dump.size} bytes, sha256 {dump.source_sha[:16]}...")


def _verify_docker_artifact(run: Run, d: DumpInfo) -> str | None:
    """Structural check of a volume / config archive. Returns a failure message or None."""
    ctx = run.ctx
    assert d.local
    try:
        if d.name == "containers":
            data = json.loads(d.local.read_text())
            if not isinstance(data, list) or not data:
                return f"{d.name}: docker inspect output is empty"
            detail = {"containers": len(data)}
        else:
            entries = 0

            def count(stream: str, _line: str) -> None:
                nonlocal entries
                entries += stream == "stdout"

            res = run_cmd(["tar", "-tf", str(d.local)], timeout=3600, should_cancel=ctx.should_cancel, on_line=count, capture_stdout=False)
            if not res.ok:
                return f"{d.name}: tar archive is unreadable: {res.tail()}"
            detail = {"entries": entries}
    except (ValueError, OSError) as e:
        return f"{d.name}: {e}"
    ctx.update_resource(d.kind, d.name, archive="passed", restore="not_applicable", application="not_applicable", details={"archive": detail})
    ctx.log("INFO", f"{d.name}: archive structure OK {detail}")
    return None


# ------------------------------------------------------------------------------------------- DATABASE_BACKUP
def stage_database_backup(run: Run) -> None:
    ctx, cfg = run.ctx, run.ctx.cfg
    ctx.set_state("DATABASE_BACKUP")
    pg = cfg.postgresql
    dbs = cfg.enabled_databases()
    if not pg or not dbs:
        return
    if len(dbs) > 1:
        ctx.log("WARNING", "multiple databases are dumped sequentially: each is internally consistent, but they are NOT mutually consistent (recorded in the report)")
    if pg.mode == "tunnel":
        _tunnel_backup(run)
        return
    rp = RemotePostgres(run.ssh, pg, run.password)
    num, ver = rp.server_version()
    tool_ver = rp.tool_version("pg_dump")
    ctx.log("INFO", f"PostgreSQL server {ver.split(',')[0] if ver else num}; remote {tool_ver}")
    if int(tool_ver.split()[-1].split(".")[0]) < num // 10000:
        raise PermanentFailure(f"remote pg_dump ({tool_ver}) is older than the server (PG {num // 10000}); install a compatible client", "pg_version")
    items: list[tuple[str, str, bool]] = [(d.name, "database", d.required) for d in dbs]
    if pg.backup_globals:
        items.append(("globals", "globals", False))
    for name, kind, required in items:
        ctx.check_cancel()
        info = DumpInfo(name, kind, f"{name}.dump" if kind == "database" else "globals.sql", server_version=ver, tool_version=tool_ver)
        info.started = ctx.now().isoformat()
        ctx.update_resource(kind, name, status="running")
        remote_file = f"{run.remote_dir}/{info.remote_name}"
        ctx.log("INFO", f"dumping {name} ...")
        try:
            if kind == "database":
                rp.dump_database(name, remote_file)
            else:
                rp.dump_globals(remote_file)
            sizes = sshops.remote_sizes(run.ssh, run.remote_dir, [info.remote_name])
            info.size = sizes.get(info.remote_name, 0)
            if info.size <= 0:
                raise CommandError(f"dump of {name} is empty")
            info.source_sha = sshops.remote_sha256(run.ssh, run.remote_dir, [info.remote_name]).get(info.remote_name, "")
            if not info.source_sha:
                raise CommandError(f"could not checksum dump of {name} on the source")
        except CommandError as e:
            if required:
                raise
            ctx.warn(f"optional resource {name} failed: {e}")
            ctx.update_resource(kind, name, status="failed", transfer="failed", sha256="failed", details={"error": str(e)[:500]})
            continue
        info.finished = ctx.now().isoformat()
        run.dumps.append(info)
        ctx.update_resource(kind, name, bytes_total=info.size, details={"server_version": ver, "pg_dump": tool_ver, "source_size": info.size})
        ctx.log("INFO", f"dump of {name}: {info.size} bytes, sha256 {info.source_sha[:16]}...")


def _tunnel_backup(run: Run) -> None:
    from ..providers.postgresql.local import client_dir

    ctx, cfg = run.ctx, run.ctx.cfg
    pg = cfg.postgresql
    assert pg
    run.tunnel_used = True
    tooldir = client_dir()
    dbdir = run.job_dir / "databases"
    items = [(d.name, "database", d.required) for d in cfg.enabled_databases()]
    if pg.backup_globals:
        items.append(("globals", "globals", False))
    with ssh_tunnel(cfg.ssh, pg.host, pg.port) as port:
        for name, kind, required in items:
            fname = f"{name}.dump" if kind == "database" else "globals.sql"
            out = dbdir / fname
            info = DumpInfo(name, kind, fname, local=out, started=ctx.now().isoformat())
            ctx.update_resource(kind, name, status="running")
            try:
                tunnel_dump(tooldir, port, pg, run.password or "", None if kind == "globals" else name, out,
                            globals_only=kind == "globals", should_cancel=ctx.should_cancel)  # fmt: skip
                info.size = out.stat().st_size
                if info.size <= 0:
                    raise CommandError(f"dump of {name} is empty")
                # source-side hash == hash of the stream we just produced (no remote file exists in tunnel mode)
                info.source_sha = sha256_file(out)
                info.tool_version = f"local pg_dump via {tooldir}"
            except CommandError as e:
                if required:
                    raise
                ctx.warn(f"optional resource {name} failed: {e}")
                ctx.update_resource(kind, name, status="failed", transfer="failed", sha256="failed")
                continue
            info.finished = ctx.now().isoformat()
            run.dumps.append(info)
            ctx.update_resource(kind, name, bytes_total=info.size)
    ctx.log("WARNING", "tunnel mode: dump artifacts are produced locally; the source-side SHA-256 is computed on the local copy")


# ----------------------------------------------------------------------------------------------- FILE_TRANSFER
def stage_file_transfer(run: Run) -> None:
    ctx, cfg = run.ctx, run.ctx.cfg
    ctx.set_state("FILE_TRANSFER")
    remote = [d for d in run.dumps if not (run.tunnel_used and d.subdir == "databases")]
    if remote:
        for d in remote:  # fetch one by one: per-resource progress
            ctx.check_cancel()
            ctx.update_resource(d.kind, d.name, status="running", bytes_total=d.size)

            def prog(done: int, _t: int | None, speed: float | None, d: DumpInfo = d) -> None:
                ctx.progress(d.kind, d.name, min(done, d.size), d.size, speed)

            (run.job_dir / d.subdir).mkdir(exist_ok=True)
            rsync.pull_files(cfg.ssh, run.remote_dir, [d.remote_name], run.job_dir / d.subdir, should_cancel=ctx.should_cancel, on_progress=prog, total=d.size)
            d.local = run.job_dir / d.subdir / d.remote_name
            ctx.progress(d.kind, d.name, d.size, d.size, None, force=True)
    for dcfg in cfg.directories:
        ctx.check_cancel()
        _sync_directory(run, dcfg)


def _meta_changed(a: dict[str, tuple[int, str]], b: dict[str, tuple[int, str]]) -> set[str]:
    return {p for p in set(a) | set(b) if a.get(p) != b.get(p)}


def _sync_directory(run: Run, dcfg: DirectoryConfig) -> None:
    ctx, cfg = run.ctx, run.ctx.cfg
    info = DirInfo(dcfg)
    run.dirs[dcfg.name] = info
    mirror = run.mirror_root / dcfg.name
    info.mirror = mirror
    ctx.update_resource("directory", dcfg.name, status="running", bytes_done=0, bytes_total=None)
    retries = cfg.verification.max_unstable_retries
    try:
        for attempt in range(retries + 1):
            pre = rsync.list_files(cfg.ssh, dcfg, ctx.should_cancel)
            ctx.log("INFO", f"{dcfg.name}: source inventory {len(pre)} files, {sum(v[0] for v in pre.values())} bytes (attempt {attempt + 1})")
            if not dcfg.incremental and mirror.exists():
                shutil.rmtree(mirror)

            def prog(done: int, total: int | None, speed: float | None) -> None:
                ctx.progress("directory", dcfg.name, done, total, speed)

            marker = run.mirror_root / f"{dcfg.name}.recheck"
            st = rsync.sync(cfg.ssh, dcfg, mirror, on_progress=prog, should_cancel=ctx.should_cancel, log=lambda lvl, m: ctx.log(lvl, m), force_checksum=marker.exists())
            marker.unlink(missing_ok=True)
            info.stats = {"transferred_bytes": st.transferred_bytes, "files_transferred": st.files_transferred, "total_files": st.total_files}
            post = rsync.list_files(cfg.ssh, dcfg, ctx.should_cancel)
            hashes = sshops.remote_sha256(run.ssh, _remote_path(dcfg), sorted(post))
            end = rsync.list_files(cfg.ssh, dcfg, ctx.should_cancel)
            unstable = _meta_changed(pre, end) | _meta_changed(post, end)
            info.source_inv, info.source_sha, info.unstable = end, hashes, unstable
            if not unstable:
                break
            ctx.log("WARNING", f"{dcfg.name}: {len(unstable)} file(s) changed during transfer" + (" - retrying" if attempt < retries else ""))
        if info.unstable:
            msg = f"{dcfg.name}: {len(info.unstable)} file(s) kept changing during transfer and are NOT verified (e.g. {sorted(info.unstable)[:3]})"
            if cfg.verification.fail_on_unstable:
                raise IntegrityFailure(msg, "unstable_files")
            ctx.warn(msg)
    except CommandError as e:
        if dcfg.required:
            raise
        ctx.warn(f"optional directory {dcfg.name} failed: {e}")
        ctx.update_resource("directory", dcfg.name, status="failed", transfer="failed")
        run.dirs.pop(dcfg.name, None)
        return
    total_bytes = sum(v[0] for v in info.source_inv.values())
    ctx.progress("directory", dcfg.name, info.stats.get("transferred_bytes", 0), info.stats.get("transferred_bytes", 0), None, force=True)
    ctx.update_resource("directory", dcfg.name, files_total=len(info.source_inv), details={"source_bytes": total_bytes, **info.stats})


def _remote_path(d: DirectoryConfig) -> str:
    return d.remote_path


# ------------------------------------------------------------------------------------------- EXPECTATIONS
def _previous_baseline(source_id: str) -> dict[str, tuple[int, int]]:
    """Per-resource (file count, bytes) of the newest published snapshot; empty for a first run."""
    with session_scope() as s:
        snap = s.scalar(select(Snapshot.id).where(Snapshot.source_id == source_id, Snapshot.status.in_(("verified", "verified_with_warnings"))).order_by(Snapshot.created_at.desc()))
        if snap is None:
            return {}
        rows = s.execute(select(SnapshotFile.resource, func.count(), func.coalesce(func.sum(SnapshotFile.size_bytes), 0)).where(SnapshotFile.snapshot_id == snap).group_by(SnapshotFile.resource))
        return {r: (int(n), int(b)) for r, n, b in rows}


def stage_expectations(run: Run) -> None:
    """Compare what was transferred with what the operator expects and with the previous snapshot. Never deletes anything:
    `warn` flags the snapshot (retention will not treat it as a good basis), `fail` quarantines before publication."""
    ctx = run.ctx
    baseline = _previous_baseline(ctx.cfg.id) if run.dirs else {}
    for name, info in run.dirs.items():
        exp = info.cfg.expectations
        findings = expectations.evaluate(name, exp, info.source_inv, baseline.get(name))
        run.expectation_findings.extend(findings)
        for f in findings:
            ctx.log("ERROR" if f.suspect and exp.action == "fail" else "WARNING", f"expectation {f.code}: {f.message}")
        suspects = [f for f in findings if f.suspect]
        if suspects and exp.action == "fail":
            raise IntegrityFailure("; ".join(f.message for f in suspects), "expectation_failed")
        for f in findings:
            ctx.warn(f.message)
        if findings:
            ctx.update_resource("directory", name, details={"expectation_findings": [f.as_dict() for f in findings]})


# ------------------------------------------------------------------------------------- CHECKSUM_VERIFICATION
def stage_checksum(run: Run) -> None:
    ctx, cfg = run.ctx, run.ctx.cfg
    ctx.set_state("CHECKSUM_VERIFICATION")
    failures: list[str] = []
    if demo_fault(ctx, "corrupt_dump") and run.dumps and run.dumps[0].local:
        _flip_byte(run.dumps[0].local)
    if demo_fault(ctx, "corrupt_media"):
        for info in run.dirs.values():
            files = [f for f in walk_files(info.mirror) if f.size > 10] if info.mirror else []
            if files and info.mirror:
                _flip_byte(info.mirror / files[0].path)
                break
    # --- database artifacts
    for d in run.dumps:
        ctx.check_cancel()
        assert d.local
        if not d.local.exists() or d.local.stat().st_size != d.size:
            ctx.update_resource(d.kind, d.name, transfer="failed", sha256="failed", status="failed")
            failures.append(f"{d.name}: size mismatch or missing after transfer")
            continue
        ctx.update_resource(d.kind, d.name, transfer="passed")
        d.local_sha = sha256_file(d.local, should_cancel=ctx.should_cancel)
        ok = d.local_sha == d.source_sha
        ctx.update_resource(d.kind, d.name, sha256="passed" if ok else "failed", status="done" if ok else "failed",
                            details={"source_sha256": d.source_sha, "destination_sha256": d.local_sha})  # fmt: skip
        ctx.log("INFO" if ok else "ERROR", f"{d.name}: SHA-256 source {d.source_sha[:16]} destination {d.local_sha[:16]} -> {'OK' if ok else 'MISMATCH'}")
        if not ok:
            failures.append(f"{d.name}: SHA-256 mismatch (source {d.source_sha}, backup {d.local_sha})")
        if d.kind == "database":
            with d.local.open("rb") as fh:
                if fh.read(5) != b"PGDMP":
                    failures.append(f"{d.name}: not a PostgreSQL custom-format archive")
        run.files.append({
            "path": f"{d.subdir}/{d.remote_name}", "resource": d.name, "size_bytes": d.size, "source_sha256": d.source_sha,
            "destination_sha256": d.local_sha, "verified": ok, "unstable": False,
        })  # fmt: skip
    # --- directories
    for name, info in run.dirs.items():
        assert info.mirror
        ctx.update_resource("directory", name, status="running")
        escaping = find_escaping_symlinks(info.mirror)
        if escaping:
            failures.append(f"{name}: symlinks escaping the directory: {escaping[:3]}")
        local = {f.path: f.size for f in walk_files(info.mirror)}
        diff = compare_inventories(
            {p: (v[0], None) for p, v in info.source_inv.items() if p not in info.unstable},
            {p: (sz, None) for p, sz in local.items() if p not in info.unstable},
            check_count=cfg.verification.verify_file_count, check_size=cfg.verification.verify_file_size, check_hash=False,
        )  # fmt: skip
        transfer_ok = diff.ok
        ctx.update_resource("directory", name, transfer="passed" if transfer_ok else "failed", details={"inventory_diff": diff.as_dict()})
        if not transfer_ok:
            failures.append(f"{name}: inventory mismatch {diff.as_dict()['counts']}")
        hash_bad: list[str] = []
        total_b = sum(local.values())
        done_b = 0
        for p in sorted(local):
            ctx.check_cancel()
            sha = sha256_file(info.mirror / p, should_cancel=ctx.should_cancel)
            info.local_sha[p] = sha
            done_b += local[p]
            if p not in info.unstable and info.source_sha.get(p) and info.source_sha[p] != sha:
                hash_bad.append(p)
            ctx.progress("directory", name, done_b, total_b, None)
        ctx.log("INFO" if not hash_bad else "ERROR", f"{name}: {len(local)} files hashed, {len(hash_bad)} SHA-256 mismatches")
        ctx.update_resource("directory", name, sha256="failed" if hash_bad else ("warning" if info.unstable else "passed"),
                            bytes_done=total_b, bytes_total=total_b, status="failed" if hash_bad or not transfer_ok else "done", restore="not_applicable", application="not_applicable",
                            details={"sha256_mismatches": hash_bad[:100], "unstable_files": sorted(info.unstable)[:100]})  # fmt: skip
        if hash_bad:
            (run.mirror_root / f"{name}.recheck").touch()  # next sync compares by checksum so corrupted mirror files are repaired
            failures.append(f"{name}: SHA-256 mismatch for {len(hash_bad)} file(s), e.g. {hash_bad[:3]}")
        for p, sz in local.items():
            ok = p not in info.unstable and info.source_sha.get(p) == info.local_sha[p]
            run.files.append({
                "path": f"{name}/{p}", "resource": name, "size_bytes": sz, "source_sha256": info.source_sha.get(p),
                "destination_sha256": info.local_sha[p], "verified": ok, "unstable": p in info.unstable,
            })  # fmt: skip
    if failures:
        raise IntegrityFailure("integrity verification failed: " + " | ".join(failures), "checksum_mismatch")
    # materialise the verified view of the mirrors inside the job directory
    for name, info in run.dirs.items():
        assert info.mirror
        target = run.job_dir / name
        if target.exists():
            shutil.rmtree(target)
        hardlink_copy(info.mirror, target)


# ------------------------------------------------------------------------------------- ARCHIVE_VERIFICATION
def stage_archive(run: Run) -> None:
    ctx, cfg = run.ctx, run.ctx.cfg
    ctx.set_state("ARCHIVE_VERIFICATION")
    failures: list[str] = []
    for d in run.dumps:
        if d.kind in ("volume", "dockerconfig"):
            if msg := _verify_docker_artifact(run, d):
                ctx.update_resource(d.kind, d.name, archive="failed", status="failed")
                failures.append(msg)
            continue
        if d.kind == "globals":
            ctx.update_resource(d.kind, d.name, archive="not_applicable", restore="not_applicable", application="not_applicable")
            if d.local:
                head = d.local.read_text(errors="replace")[:20000]
                if "PostgreSQL database cluster dump" not in head and "CREATE ROLE" not in head:
                    ctx.warn("globals.sql does not look like a pg_dumpall --globals-only file")
            continue
        assert d.local
        if not cfg.verification.verify_archives:
            ctx.update_resource(d.kind, d.name, archive="not_tested")
            continue
        try:
            d.meta = list_archive(d.local)
            ctx.update_resource(d.kind, d.name, archive="passed", details={"archive": {k: d.meta.get(k) for k in ("toc_entries", "server", "tool", "extensions", "schemas")}})
            ctx.log("INFO", f"{d.name}: pg_restore --list OK ({d.meta['toc_entries']} TOC entries, dumped from PG {d.meta.get('server')})")
        except CommandError as e:
            ctx.update_resource(d.kind, d.name, archive="failed", status="failed")
            failures.append(f"{d.name}: {e}")
    if failures:
        raise IntegrityFailure("archive verification failed: " + " | ".join(failures), "archive_invalid")
    for name, info in run.dirs.items():
        if not (cfg.verification.verify_archives and info.cfg.verify_archives):
            ctx.update_resource("directory", name, archive="not_tested")
            continue
        root = run.job_dir / name
        res: dict[str, Any] = {"passed": 0, "failed": [], "not_tested": 0}
        for f in walk_files(root):
            ctx.check_cancel()
            low = f.path.lower()
            if not low.endswith((".tar", ".gz", ".tgz", ".bz2", ".tbz2", ".xz", ".txz", ".zip", ".dump", ".backup", ".pgdump", ".sql")):
                continue
            status, detail = verify_archive(root / f.path)
            if status == "passed":
                res["passed"] += 1
            elif status == "failed":
                res["failed"].append(f"{f.path}: {detail}")
            else:
                res["not_tested"] += 1
        if res["failed"]:
            # The source already holds a corrupt archive. It was copied faithfully (checksums match); the snapshot is kept
            # but flagged loudly rather than silently reported as healthy.
            ctx.update_resource("directory", name, archive="failed", details={"archives": res})
            ctx.warn(f"{name}: {len(res['failed'])} archive(s) on the SOURCE are corrupt, e.g. {res['failed'][:2]}")
        elif res["not_tested"]:
            # reported (never as "passed") but not a job-level warning: plain .sql / unknown formats are common
            ctx.update_resource("directory", name, archive="warning" if res["passed"] else "not_tested", details={"archives": res})
            ctx.log("INFO", f"{name}: {res['not_tested']} archive file(s) are structurally unverified (unsupported format); {res['passed']} verified")
        elif res["passed"]:
            ctx.update_resource("directory", name, archive="passed", details={"archives": res})
        else:
            ctx.update_resource("directory", name, archive="not_applicable", details={"archives": res})


# ------------------------------------------------------------------------------------------- RESTORE_TEST
def stage_restore(run: Run) -> None:
    ctx, cfg = run.ctx, run.ctx.cfg
    ctx.set_state("RESTORE_TEST")
    dbs = {d.name: d for d in cfg.enabled_databases()}
    enabled = ctx.settings.restore_test_enabled and cfg.verification.database_restore_test
    inject_restore_failure = demo_fault(ctx, "restore_fail")
    media_dirs = {n: run.job_dir / n for n in run.dirs}
    failures: list[str] = []
    for d in run.dumps:
        if d.kind != "database":
            continue
        if not enabled:
            ctx.update_resource("database", d.name, restore="not_tested", application="not_tested")
            continue
        ctx.update_resource("database", d.name, restore="pending")
        assert d.local
        try:
            dbcfg = dbs[d.name]
            if inject_restore_failure:
                dbcfg = dbcfg.model_copy(update={"required_tables": [*dbcfg.required_tables, "public.__table_that_does_not_exist__"]})
            r = run_restore_test(ctx.settings, ctx.job_id, dbcfg, d.local, d.meta, media_dirs, should_cancel=ctx.should_cancel, log=ctx.log)
            has_app = bool(dbs[d.name].required_tables or dbs[d.name].queries or dbs[d.name].min_row_counts or dbs[d.name].media_references or dbs[d.name].required_schemas or dbs[d.name].required_extensions)
            ctx.update_resource("database", d.name, restore="passed", application="passed" if has_app else "not_tested", details={"restore": r})
            run.restore_results.append(r)
            ctx.log("INFO", f"{d.name}: restore test passed in {r['duration_s']}s ({r['table_count']} tables)")
        except RestoreTestFailed as e:
            ctx.update_resource("database", d.name, restore="failed", application="failed" if e.result.get("checks") else "pending", status="failed", details={"restore": e.result})
            run.restore_results.append(e.result)
            failures.append(f"{d.name}: {e}")
            ctx.log("ERROR", f"{d.name}: restore test FAILED: {e}")
    if not enabled and any(d.kind == "database" for d in run.dumps):
        ctx.warn("database restore testing is disabled: backups are NOT proven restorable")
    if failures:
        raise IntegrityFailure("restore test failed: " + " | ".join(failures), "restore_failed")


# --------------------------------------------------------------------------------------- REPOSITORY_COMMIT
def stage_commit(run: Run) -> str:
    ctx, cfg, st = run.ctx, run.ctx.cfg, run.ctx.settings
    ctx.set_state("REPOSITORY_COMMIT")
    started = ctx.started_at()
    data_time = run.snapshot_time or started
    rel = verified_rel_path(cfg.id, started, ctx.job_id, st.timezone)
    dest = st.verified_dir / rel
    with session_scope() as s:
        res_rows = s.scalars(select(JobResource).where(JobResource.job_id == ctx.job_id)).all()
        resources = [
            {"kind": r.kind, "name": r.name, "required": r.required, "transfer": r.transfer, "sha256": r.sha256, "archive": r.archive,
             "restore": r.restore, "application": r.application} for r in res_rows
        ]  # fmt: skip
    all_files_verified = all(f["verified"] for f in run.files)
    has_db = any(d.kind == "database" for d in run.dumps)
    restore_ok = (not has_db) or (bool(run.restore_results) and all(r["status"] == "passed" for r in run.restore_results))
    verification: dict[str, Any] = {
        "transfer_complete": all(r["transfer"] == "passed" for r in resources if r["kind"] != "globals" or r["transfer"] != "pending"),
        "checksum_passed": all_files_verified and not any(r["sha256"] == "failed" for r in resources),
        "archive_valid": not any(r["archive"] == "failed" for r in resources),
        "restore_test_passed": has_db and restore_ok,
        "restore_test_status": "not_applicable" if not has_db else ("passed" if restore_ok else ("not_tested" if not run.restore_results else "failed")),
    }
    if run.verification_extra:
        verification.update(run.verification_extra)
    if run.expectation_findings:  # only present when something was found, so clean manifests are unchanged
        suspect = any(f.suspect for f in run.expectation_findings)
        verification["expectations"] = {"status": "suspect" if suspect else "note", "findings": [f.as_dict() for f in run.expectation_findings]}
    warnings = list(ctx.warnings)
    consistency_label = run.consistency_label or cfg.consistency.mode
    guarantees = run.guarantees or GUARANTEES[cfg.consistency.mode]
    consistency_class = run.consistency_class or ("LIVE_FILE_COPY" if cfg.consistency.mode == "best_effort" else "UNKNOWN")
    verification_class = run.verification_class or (
        "RESTORE_VERIFIED" if has_db and restore_ok and run.restore_results else "CHECKSUM_VERIFIED" if verification["checksum_passed"] and run.files else "NOT_VERIFIED"
    )
    manifest = mf.build_manifest(
        job_id=ctx.job_id, source_id=cfg.id, created_at=data_time, consistency_mode=consistency_label,
        guarantees=guarantees, config_revision=ctx.revision, files=run.files,
        verification=verification, resources=resources, storage_mode=st.storage_mode, warnings=warnings,
        extra={"consistency_class": consistency_class, "verification_class": verification_class, **(run.manifest_extra or {})},
    )  # fmt: skip
    size = sum(f["size_bytes"] for f in run.files)
    if dest.exists():  # crash-resume: already published by a previous attempt
        ctx.log("INFO", f"already published at {rel}; finalising metadata only")
        _data, ok = mf.load_and_verify(dest)
        if not ok:
            raise PermanentFailure("existing published manifest failed signature verification", "tampered")
        restic_id = (json.loads((dest / "snapshot.json").read_text()).get("restic_snapshot_id") if (dest / "snapshot.json").exists() else None)
        manifest_sha = sha256_file(dest / "manifest.json")
    else:
        manifest_sha = mf.write_manifest(run.job_dir, manifest)  # also stored inside the snapshot payload
        report = _report(run, manifest, size, rel)
        (run.job_dir / "verification.json").write_text(json.dumps({"verification": verification, "resources": resources, "restore": run.restore_results}, indent=1, sort_keys=True))
        restic_id = None
        if st.storage_mode == "restic":
            repo = Restic(st.repositories_dir / cfg.id, st)
            repo.init()
            ctx.log("INFO", "committing snapshot to encrypted restic repository")
            summ = repo.backup(run.job_dir, host=cfg.id, tags=[f"job:{ctx.job_id}", f"source:{cfg.id}"], time_iso=data_time.strftime("%Y-%m-%d %H:%M:%S"), should_cancel=ctx.should_cancel)
            restic_id = summ["snapshot_id"]
            if not repo.snapshot_exists(restic_id):
                raise PermanentFailure("committed restic snapshot is not readable", "repo_commit")
            ctx.log("INFO", f"restic snapshot {restic_id[:8]} ({summ.get('data_added', 0)} bytes added after dedup)")
            report["restic"] = {"snapshot_id": restic_id, "base_path": str(run.job_dir), "data_added": summ.get("data_added"), "files_new": summ.get("files_new")}
            tmp = st.verified_dir / f".tmp-{ctx.job_id}"
            if tmp.exists():
                shutil.rmtree(tmp)
            tmp.mkdir(parents=True)
            for n in ("manifest.json", "manifest.sig", "checksums.sha256", "verification.json"):
                shutil.copy2(run.job_dir / n, tmp / n)
            (tmp / "snapshot.json").write_text(json.dumps({"restic_snapshot_id": restic_id, "repository": str(repo.repo), "base_path": str(run.job_dir)}, indent=1))
            (tmp / "backup-report.json").write_text(json.dumps(report, indent=1, sort_keys=True))
            atomic_publish(tmp, dest)
            shutil.rmtree(run.job_dir, ignore_errors=True)
        else:
            (run.job_dir / "backup-report.json").write_text(json.dumps(report, indent=1, sort_keys=True))
            atomic_publish(run.job_dir, dest)
    final = "COMPLETED_WITH_WARNINGS" if warnings or not restore_ok or not all_files_verified else "COMPLETED"
    snap_id = new_id()
    with session_scope() as s:
        snap = Snapshot(
            id=snap_id, source_id=cfg.id, job_id=ctx.job_id, created_at=data_time, storage_mode=st.storage_mode, restic_snapshot_id=restic_id,
            verified_path=rel, logical_size=size, file_count=len(run.files), status="verified" if final == "COMPLETED" else "verified_with_warnings",
            consistency_mode=consistency_label, verification=verification, manifest_sha256=manifest_sha, config_revision=ctx.revision,
            consistency_class=consistency_class, verification_class=verification_class, application=run.application,
        )  # fmt: skip
        s.add(snap)
        s.flush()
        s.bulk_insert_mappings(SnapshotFile, [  # type: ignore[arg-type]
            {"snapshot_id": snap_id, "path": f["path"], "resource": f["resource"], "size_bytes": f["size_bytes"], "sha256": f["destination_sha256"]} for f in run.files
        ])
        job = s.get(Job, ctx.job_id)
        assert job
        job.snapshot_id = snap_id
        job.report_path = f"{rel}/backup-report.json"
        job.size_bytes = size
        job.integrity_status = "passed" if verification["checksum_passed"] and verification["archive_valid"] else "warning"
        job.restore_status = str(verification["restore_test_status"])
        job.result = {"verification": verification, "resources": resources, "restore": run.restore_results, "snapshot_path": rel}
        job.warnings = warnings
    return final


def _report(run: Run, manifest: dict, size: int, rel: str) -> dict:
    ctx = run.ctx
    with session_scope() as s:
        job = s.get(Job, ctx.job_id)
        assert job
        durations = job.stage_durations
        transitions = {"attempts": job.attempt, "retries": job.retry_count}
    return {
        "schema_version": 1,
        "job_id": ctx.job_id,
        "source_id": ctx.cfg.id,
        "source_name": ctx.cfg.name,
        "created_at": manifest["created_at"],
        "finished_at": ctx.now().isoformat(),
        "consistency": {"mode": run.consistency_label or ctx.cfg.consistency.mode, "guarantees": run.guarantees or GUARANTEES[ctx.cfg.consistency.mode]},
        "storage": {"mode": ctx.settings.storage_mode, "verified_path": rel, "host_backup_root": ctx.settings.host_backup_root},
        "logical_size_bytes": size,
        "file_count": len(run.files),
        "databases": [
            {"name": d.name, "kind": d.kind, "size_bytes": d.size, "sha256": d.local_sha, "server_version": d.server_version,
             "dump_tool": d.tool_version, "started": d.started, "finished": d.finished} for d in run.dumps if d.subdir == "databases"
        ],
        "docker": [
            {"name": d.name, "kind": d.kind, "size_bytes": d.size, "sha256": d.local_sha, "started": d.started, "finished": d.finished}
            for d in run.dumps if d.subdir == "docker"
        ],  # fmt: skip
        "directories": {n: {"files": len(i.source_inv), "unstable_files": sorted(i.unstable)[:200], **i.stats} for n, i in run.dirs.items()},
        "verification": manifest["verification"],
        "restore_tests": run.restore_results,
        "warnings": list(ctx.warnings),
        "stage_durations_s": durations,
        **transitions,
        **({"application": run.manifest_extra} if run.manifest_extra else {}),
        "notes": [
            "A restore test proves the data can be loaded into an empty PostgreSQL database. It does not validate production roles, ownership, privileges or full application recovery; see docs/RESTORE_GUIDE.md.",
        ],
    }  # fmt: skip


def quarantine(ctx: JobContext, failure: PermanentFailure) -> Path | None:
    """Move unverified artifacts out of the publish path. They are never snapshots."""
    st = ctx.settings
    src = st.staging_dir / ctx.cfg.id / ctx.job_id
    if not src.exists():
        return None
    dest = st.quarantine_dir / ctx.cfg.id / ctx.job_id
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        shutil.rmtree(dest)
    shutil.move(str(src), str(dest))
    (dest / "FAILURE.json").write_text(json.dumps({"job_id": ctx.job_id, "code": failure.code, "message": str(failure), "at": datetime.now().isoformat(), "size": dir_size(dest).logical}, indent=1))
    return dest


__all__ = ["execute_backup", "quarantine", "PermanentFailure", "IntegrityFailure", "TransientFailure", "StorageError"]

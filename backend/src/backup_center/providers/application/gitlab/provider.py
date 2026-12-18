"""GitLab native backup provider: `gitlab-backup create` in the GitLab container (Docker or Docker Compose), run detached so that
an SSH loss or a Backup Center restart can be reconciled instead of repeated.

Not an atomic snapshot: PostgreSQL, Gitaly repositories, uploads and the other components are written one after another while
GitLab keeps running. The `quiesce_workers` consistency option (explicit, off by default) stops puma and sidekiq for the generation
window and always restores them.
"""

from __future__ import annotations

import json
import re
import shlex
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ....core.config import GitLabConfig, Settings, SourceConfig
from ...proc import CommandError
from ...ssh.client import SSHClient
from ..base import (
    ApplicationBackupProvider,
    Check,
    ConsistencyClass,
    ProviderCapabilities,
    ProviderContext,
    RemoteArtifact,
    VerificationReport,
)
from ..stages import RemoteStateUnknown, StageError, TransientStageError
from . import config_scan, discovery, remote, verify
from .remote import ARTIFACT_SUFFIX, Target, backup_name


def now() -> datetime:
    return datetime.now(UTC)


def sleep(seconds: float) -> None:
    time.sleep(seconds)


POLL_SECONDS = 15
NOSTART_GRACE_SECONDS = 120
QUIESCE_SERVICES = ("puma", "sidekiq")
_ARTIFACT_RE = re.compile(r"^/[A-Za-z0-9_./-]+/bc[0-9a-f]{12}_gitlab_backup\.tar$")


class RemoteBackupActive(StageError):
    code = "remote_backup_active"


class GitLabBackupFailed(StageError):
    code = "gitlab_backup_failed"


class GitLabProvider(ApplicationBackupProvider):
    subdir = "gitlab"
    display_name = "GitLab"

    def own_name(self, execution_id: str) -> str | None:
        return backup_name(execution_id)

    def tidy_remote(self, ctx: ProviderContext) -> None:
        """Remove this execution's private directory once nothing of it is running (the archive in GitLab's own directory is kept)."""
        rem = ctx.store.get()["remote"]
        name = rem.get("name")
        if not name or not rem.get("remote_dir"):
            return
        if remote.probe(ctx.ssh, rem["remote_dir"], name)["state"] in ("running",):
            return
        cid = remote.resolve_container(ctx.ssh, ctx.app)
        if remote.container_runs(ctx.ssh, cid, name):
            return
        self._remove_remote(ctx.ssh, ctx.app, cid, rem["remote_dir"], name)
        ctx.store.mark(ctx.store.get()["status"], remote_cleaned=True)

    capabilities = ProviderCapabilities(
        key="gitlab", display_name="GitLab", config_model=GitLabConfig, deployment_types=("docker", "docker-compose"),
        consistency_classes=(ConsistencyClass.APPLICATION_NATIVE, ConsistencyClass.APPLICATION_QUIESCED),
        verification_methods=("sha256 source vs destination", "tar structure and member-name safety", "backup_information.yml (version, skipped components)", "configuration coverage"),
    )

    # ------------------------------------------------------------------------------------------------ discovery
    def discover(self, ssh: SSHClient, hint: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        return discovery.discover(ssh, hint)

    def validate(self, cfg: SourceConfig) -> list[str]:
        app = cfg.application
        errs: list[str] = []
        if app is None:
            return ["no application section"]
        if cfg.consistency.mode != "best_effort":
            errs.append("consistency hooks (write_freeze / filesystem_snapshot) are not used by the GitLab provider; use application.consistency")
        return errs

    # ------------------------------------------------------------------------------------------------ preflight
    def preflight(self, ssh: SSHClient, cfg: SourceConfig, settings: Settings, *, own_name: str | None = None, resuming: bool = False) -> list[Check]:
        app = cfg.application
        assert isinstance(app, GitLabConfig)
        out: list[Check] = []
        for t in ("docker", "flock", "setsid", "nohup", "sha256sum", "rsync", "tar", "df"):
            r = ssh.exec_shell(f"command -v {t}", check=False, timeout=30)
            out.append(Check(f"remote tool: {t}", r.ok, r.stdout.strip() or "not found"))
        if not all(c.ok for c in out):
            return out
        try:
            ver = ssh.exec(["docker", "version", "--format", "{{.Server.Version}}"], timeout=60).stdout.strip()
            out.append(Check("docker daemon", True, f"server {ver}"))
        except CommandError as e:
            return [*out, Check("docker daemon", False, f"not reachable by the SSH user (docker group / socket permission?): {e}")]
        if app.deployment == "docker-compose":
            r = ssh.exec(["docker", "compose", "version", "--short"], check=False, timeout=60)
            out.append(Check("docker compose", r.ok, r.stdout.strip() or "plugin not available"))
            r = ssh.exec_shell(f"test -r {shlex.quote(app.compose_file or '')}", check=False, timeout=30)
            out.append(Check(f"compose file {app.compose_file}", r.ok, "readable" if r.ok else "not readable"))
        try:
            cid = remote.resolve_container(ssh, app)
            info = json.loads(ssh.exec(["docker", "inspect", "--type", "container", cid], timeout=60).stdout)[0]
        except (CommandError, ValueError, IndexError) as e:
            return [*out, Check("gitlab container", False, str(e)[:300])]
        st = info.get("State") or {}
        running = bool(st.get("Running")) and not st.get("Paused")
        out.append(Check("gitlab container running", running, f"{info.get('Name', '').lstrip('/')} ({st.get('Status')})"))
        health = (st.get("Health") or {}).get("Status")
        if health:
            out.append(Check("gitlab container health", health == "healthy", health, "warning"))
        if not running:
            return out
        target = Target(app)
        r = ssh.exec(target.container_argv("sh", "-c", "command -v gitlab-backup"), check=False, timeout=60)
        out.append(Check("backup command gitlab-backup", r.ok, r.stdout.strip() or "not found in the container"))
        r = ssh.exec(target.container_argv("sh", "-c", f"test -d {shlex.quote(app.backup_path)} && test -w {shlex.quote(app.backup_path)}"), check=False, timeout=60)
        out.append(Check(f"backup directory {app.backup_path}", r.ok, "writable" if r.ok else "missing or not writable inside the container"))
        if app.include_config:
            r = ssh.exec(target.container_argv("sh", "-c", f"test -r {shlex.quote(app.config_path)}/gitlab-secrets.json"), check=False, timeout=60)
            out.append(Check("gitlab-secrets.json readable", r.ok, "present" if r.ok else "not found: a restored GitLab could not decrypt stored secrets", "warning"))
        for f in app.extra_files:
            r = ssh.exec_shell(f"test -f {shlex.quote(f)} && test -r {shlex.quote(f)}", check=False, timeout=30)
            out.append(Check(f"extra file {f}", r.ok, "readable" if r.ok else "not readable", "warning"))
        if not resuming:
            out += self._active_and_space(ssh, cfg, cid, own_name)
        if app.consistency == "quiesce_workers":
            out.append(Check("maintenance mode", True, "puma and sidekiq will be stopped during generation and restored afterwards (GitLab web/API unavailable meanwhile)", "warning"))
        if settings.storage_mode != "restic" and app.include_config:
            out.append(Check("storage encryption", False, "storage_mode=filesystem: configuration and secrets would be stored unencrypted", "warning"))
        return out

    def _active_and_space(self, ssh: SSHClient, cfg: SourceConfig, cid: str, own_name: str | None) -> list[Check]:
        app = cfg.application
        assert isinstance(app, GitLabConfig)
        out: list[Check] = []
        try:
            active = [ln for ln in remote.container_runs(ssh, cid) if not (own_name and own_name in ln)]
            out.append(Check("no other GitLab backup running", not active, "none" if not active else f"{len(active)} process(es): {active[0][:120]}"))
        except CommandError as e:
            out.append(Check("no other GitLab backup running", False, f"could not check: {str(e)[:200]}"))
        lock = remote.lock_path(cfg.ssh.remote_tmp_dir, cfg.id)
        r = ssh.exec_shell(f"exec 9>>{shlex.quote(lock)} && flock -n 9", check=False, timeout=30)
        if not own_name or not r.ok:
            out.append(Check("remote backup lock free", r.ok, "free" if r.ok else f"held by another execution ({lock})"))
        r = ssh.exec(Target(app).container_argv("df", "-Pk", app.backup_path), check=False, timeout=60)
        lines = r.stdout.strip().splitlines()
        free = int(lines[-1].split()[3]) * 1024 if r.ok and len(lines) >= 2 else None
        need = _estimate_need(cfg.id, app)
        if free is None:
            out.append(Check("source disk space", False, "could not read free space in the backup directory", "warning"))
        elif need and free < need:
            out.append(Check("source disk space", False, f"free {free // 1024**2} MiB, estimated need {need // 1024**2} MiB (1.3 x last backup)"))
        else:
            out.append(Check("source disk space", True, f"free {free // 1024**2} MiB" + ("" if need else " (no previous backup to estimate from)")))
        r = ssh.exec_shell(f"df -Pk {shlex.quote(cfg.ssh.remote_tmp_dir)} | tail -n 1", check=False, timeout=30)
        parts = r.stdout.split()
        if r.ok and len(parts) >= 4 and parts[3].isdigit():
            out.append(Check("remote staging space", True, f"free {int(parts[3]) // 1024} MiB in {cfg.ssh.remote_tmp_dir} (needed only when the archive cannot be read in place)", "warning"))
        if app.strategy == "copy":
            out.append(Check("STRATEGY=copy", True, "needs additional temporary space on the host while the backup runs", "warning"))
        return out

    # ------------------------------------------------------------------------------------------------ lock / prepare
    def prepare(self, ctx: ProviderContext) -> dict[str, Any]:
        app: GitLabConfig = ctx.app
        orphans = self._sweep_orphans(ctx)
        if "inventory_before" not in ctx.store.get()["info"]:
            try:
                ctx.store.merge("info", inventory_before=self.recovery_inventory(ctx))
            except CommandError as e:
                ctx.log("INFO", f"inventory before the backup not available: {str(e)[:120]}")
        remote.ensure_dir(ctx.ssh, ctx.remote_dir)
        ctx.store.merge("remote", remote_dir=ctx.remote_dir, name=backup_name(ctx.execution_id), lock=remote.lock_path(ctx.cfg.ssh.remote_tmp_dir, ctx.cfg.id))
        cid = remote.resolve_container(ctx.ssh, app)
        gl, runners = discovery.list_gitlab_containers(ctx.ssh)
        found = next((c for c in gl if c["id"].startswith(cid[:12]) or c["name"] == cid), {"id": cid, "name": cid, "image": "", "state": "running"})
        facts = discovery.inspect_installation(ctx.ssh, found, runners)
        ctx.store.merge(
            "info", deployment_type=app.deployment, container_id=facts["container_id"], container_name=facts["container"], image=facts["image"], edition=facts["edition"],
            version=facts["version"], settings=facts["settings"], runners_detected=facts["runners_detected"], discovery_incomplete=facts["incomplete"],
        )
        if facts["version"] is None:
            ctx.warn("the GitLab version could not be detected: the backup is still made, but version-specific recovery instructions will be incomplete")
        return {"remote_dir": ctx.remote_dir, "orphans_cleaned": orphans, "version": facts["version"], "edition": facts["edition"]}

    def _sweep_orphans(self, ctx: ProviderContext) -> list[str]:
        """Executions of this source that ended without cleanup. A still-running generation blocks this run (never overridden by a
        lost connection); a finished or dead one is cleaned, which is also how a stale lock disappears (the kernel releases flock)."""
        from ..stages import executions_for_source

        app: GitLabConfig = ctx.app
        cleaned: list[str] = []
        for ex in executions_for_source(ctx.cfg.id, uncleaned_only=True):
            if ex["id"] == ctx.execution_id or ex["status"] == "running":
                continue
            ex_status = "failed" if ex["status"] == "orphaned" else ex["status"]
            rem = ex.get("remote") or {}
            exec_dir, name = rem.get("remote_dir"), rem.get("name")
            if not exec_dir or not name:
                continue
            try:
                st = remote.probe(ctx.ssh, exec_dir, name)
                if st["state"] == "nostart":
                    st = {"state": "dead"}
                cid = remote.resolve_container(ctx.ssh, app)
                alive = st["state"] == "running" or bool(remote.container_runs(ctx.ssh, cid, name))
            except CommandError as e:
                raise TransientStageError(f"could not reconcile earlier execution {ex['id']}: {e}") from e
            if alive:
                raise RemoteBackupActive(f"an earlier execution ({ex['id']}) is still generating a GitLab backup on the host; this run waits for the next schedule")
            self._end_quiesce_for(ctx.ssh, app, rem, ctx)
            self._remove_remote(ctx.ssh, app, cid, exec_dir, name)
            from ..stages import ExecutionStore

            ExecutionStore(ex["id"], ex["job_id"], ctx.cfg.id, "gitlab").mark(ex_status, remote_cleaned=True)
            cleaned.append(ex["id"])
            ctx.log("INFO", f"cleaned remote leftovers of finished execution {ex['id']}")
        return cleaned

    # ------------------------------------------------------------------------------------------------ inventory
    INVENTORY_SQL = "SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM projects), (SELECT count(*) FROM issues), (SELECT count(*) FROM merge_requests)"
    SAMPLE_SQL = "SELECT r.path FROM projects p JOIN routes r ON r.source_id = p.id AND r.source_type = 'Project' ORDER BY p.id LIMIT {n}"

    def recovery_inventory(self, ctx: ProviderContext) -> dict[str, Any]:
        """Row counts and a few project paths straight from GitLab's database (`gitlab-psql`, read-only SELECTs). Names only; no content."""
        app: GitLabConfig = ctx.app
        if not app.capture_inventory:
            return {}
        n = app.restore_verification.sample_projects if app.restore_verification else 3
        base = ["gitlab-psql", "-d", "gitlabhq_production", "-t", "-A", "-F", "|", "-c"]
        r = ctx.ssh.exec(Target(app).container_argv(*base, self.INVENTORY_SQL), check=False, timeout=120)
        parts = r.stdout.strip().split("|") if r.ok else []
        if len(parts) != 4 or not all(p.strip().isdigit() for p in parts):
            return {}
        inv: dict[str, Any] = {"counts": dict(zip(("users", "projects", "issues", "merge_requests"), (int(p) for p in parts), strict=True)), "at": now().isoformat()}
        if n:
            r = ctx.ssh.exec(Target(app).container_argv(*base, self.SAMPLE_SQL.format(n=int(n))), check=False, timeout=120)
            paths = [ln.strip() for ln in r.stdout.splitlines() if re.fullmatch(r"[A-Za-z0-9_./-]{1,255}", ln.strip())] if r.ok else []
            inv["sample_projects"] = paths
        return inv

    # ------------------------------------------------------------------------------------------------ generation
    def create_backup(self, ctx: ProviderContext) -> dict[str, Any]:
        app: GitLabConfig = ctx.app
        ssh, store = ctx.ssh, ctx.store
        name = backup_name(ctx.execution_id)
        exec_dir = ctx.remote_dir
        cid = remote.resolve_container(ssh, app)
        target = Target(app)
        argv = remote.generation_argv(target, name)
        quiesce = app.consistency == "quiesce_workers"
        path = f"{app.backup_path.rstrip('/')}/{name}{ARTIFACT_SUFFIX}"

        def probe() -> dict[str, Any]:
            """Host state, reconciled with what is really running in the container: the wrapper (and its docker client) can be gone
            or killed while GitLab's own process keeps going, so a missing/failed wrapper is only trusted when the container agrees."""
            last: Exception | None = None
            for i in range(5):
                try:
                    st = remote.probe(ssh, exec_dir, name)
                    if st["state"] in ("dead", "nostart") or (st["state"] == "finished" and st.get("exit_code") != 0):
                        if remote.container_runs(ssh, cid, name):
                            return {"state": "running", "orphan_in_container": True}
                    return st
                except CommandError as e:
                    last = e
                    if not e.transient:
                        raise
                    ctx.job.check_cancel()
                    sleep(min(10 * (i + 1), 30))
            raise TransientStageError(f"cannot reach the production host to reconcile the GitLab backup: {last}")

        st = probe()
        launched = False
        while True:
            state = st["state"]
            if state == "running":
                st = self._wait_running(ctx, probe, app.backup_timeout_seconds, exec_dir, st)
                if quiesce:
                    self._end_quiesce(ctx, cid)
                continue
            if state == "finished":
                code = st.get("exit_code")
                if code == 75:
                    raise RemoteBackupActive("another GitLab backup holds the remote lock on the host")
                if code == 0:
                    break
                log_tail = remote.tail_log(ssh, exec_dir, 20)
                if self._archive_ready(ctx, target, path):
                    ctx.warn(f"the docker client of the backup ended with exit code {code}, but the archive is complete: relying on archive verification")
                    break
                hint = " Hint: 'file changed as we read it' means live files changed while GitLab archived them; set application.strategy: copy." if "file changed as we read it" in log_tail else ""
                raise GitLabBackupFailed(f"gitlab-backup exited with code {code}: {log_tail[-800:]}{hint}")
            if state == "dead":
                if self._archive_ready(ctx, target, path):
                    ctx.warn("the backup process ended without reporting a result, but the archive is complete: relying on archive verification")
                    st = {"state": "finished", "exit_code": None}
                    break
                ctx.warn("an earlier generation of this execution ended without a result and left no usable archive: its partial archive is removed and the backup is generated again")
                self._remove_artifact(ssh, app, cid, name)
                ssh.exec_shell(f"rm -f -- {shlex.quote(exec_dir)}/pid {shlex.quote(exec_dir)}/exit", check=False, timeout=30)
                store.merge("remote", generation_runs=int(store.get()["remote"].get("generation_runs", 0)) + 1)
            requested = store.get()["remote"].get("launch_requested_at")
            if state == "nostart" and requested:
                age = (now() - datetime.fromisoformat(requested)).total_seconds()
                if age < NOSTART_GRACE_SECONDS:
                    ctx.log("INFO", f"launch was requested {int(age)}s ago but not confirmed: waiting before deciding")
                    sleep(10)
                    ctx.job.check_cancel()
                    st = probe()
                    continue
            if launched:
                raise RemoteStateUnknown("the GitLab backup was started but its state cannot be confirmed; not starting another one")
            if quiesce:
                self._begin_quiesce(ctx, cid)
            rem = store.get()["remote"]
            store.merge("remote", launch_requested_at=now().isoformat(), generation_runs=int(rem.get("generation_runs", 0)) + (1 if state != "dead" else 0))
            ctx.log("INFO", f"starting GitLab backup (BACKUP={name}) on the host, detached from the SSH session")
            try:
                res = remote.launch_generation(ssh, argv, exec_dir, remote.lock_path(ctx.cfg.ssh.remote_tmp_dir, ctx.cfg.id))
            except CommandError as e:
                if not e.transient:
                    raise
                launched = True  # the host may have started it: reconcile instead of starting again
                sleep(10)
                st = probe()
                continue
            if res == "locked":
                raise RemoteBackupActive("another GitLab backup holds the remote lock on the host")
            launched = launched or res == "unconfirmed"
            store.merge("remote", launched_at=now().isoformat())
            st = probe()
            launched = launched or st["state"] == "nostart"
        if quiesce:
            self._end_quiesce(ctx, cid)
        store.merge("remote", exit_code=st.get("exit_code"), finished_at=now().isoformat())
        r = ssh.exec(target.container_argv("stat", "-c", "%s", path), check=False, timeout=60)
        if not r.ok or not r.stdout.strip().isdigit() or int(r.stdout.strip()) <= 0:
            raise GitLabBackupFailed(f"gitlab-backup reported success but {path} does not exist or is empty: {remote.tail_log(ssh, exec_dir, 20)[-400:]}")
        store.merge("remote", container_artifact=path)
        return {"exit_code": st.get("exit_code"), "container_artifact": path, "size": int(r.stdout.strip())}

    def _wait_running(self, ctx: ProviderContext, probe: Any, limit: int, exec_dir: str, st: dict[str, Any]) -> dict[str, Any]:
        started = ctx.store.get()["remote"].get("launched_at") or ctx.store.get()["remote"].get("launch_requested_at") or now().isoformat()
        if st.get("orphan_in_container"):
            ctx.log("INFO", "the GitLab backup of this execution is running inside the container (its host-side wrapper is gone): waiting for it")
        else:
            ctx.log("INFO", "a generation for this execution is already running on the host: waiting for it (no second backup is started)")
        while st["state"] == "running":
            ctx.job.check_cancel()
            elapsed = (now() - datetime.fromisoformat(started)).total_seconds()
            if elapsed > limit:
                raise GitLabBackupFailed(f"the GitLab backup is still running after {int(elapsed)}s (limit {limit}s); it was left running and will be reconciled by the next run")
            tail = remote.tail_log(ctx.ssh, exec_dir, 3).splitlines()
            ctx.log("INFO", f"GitLab backup running ({int(elapsed)}s)" + (f": {tail[-1][:200]}" if tail else ""))
            sleep(POLL_SECONDS)
            st = probe()
        return st

    def _archive_ready(self, ctx: ProviderContext, target: Target, path: str) -> bool:
        """The archive of this execution exists and is structurally complete (`tar -tf` reads every header)."""
        r = ctx.ssh.exec(target.container_argv("stat", "-c", "%s", path), check=False, timeout=60)
        if not (r.ok and r.stdout.strip().isdigit() and int(r.stdout.strip()) > 0):
            return False
        argv = target.container_argv("tar", "-tf", path)
        res = ctx.ssh.exec_shell(" ".join(shlex.quote(a) for a in argv) + " >/dev/null", check=False, timeout=3600)
        return bool(res.ok)

    # ------------------------------------------------------------------------------------------------ quiesce
    def _service_state(self, ssh: SSHClient, app: GitLabConfig, svc: str) -> bool:
        r = ssh.exec(Target(app).container_argv("gitlab-ctl", "status", svc), check=False, timeout=120)
        return r.stdout.strip().startswith("run:")

    def _begin_quiesce(self, ctx: ProviderContext, cid: str) -> None:
        app: GitLabConfig = ctx.app
        was_running = [s for s in QUIESCE_SERVICES if self._service_state(ctx.ssh, app, s)]
        ctx.store.merge("remote", quiesced=was_running, quiesce_active=True)  # recorded BEFORE stopping: a crash must still restore
        ctx.warn(f"maintenance mode: stopping {', '.join(was_running) or 'nothing (already stopped)'} for the generation window")
        for s in was_running:
            ctx.ssh.exec(Target(app).container_argv("gitlab-ctl", "stop", s), timeout=300)

    def _end_quiesce(self, ctx: ProviderContext, cid: str) -> None:
        self._end_quiesce_for(ctx.ssh, ctx.app, ctx.store.get()["remote"], ctx, store=ctx.store)

    def _end_quiesce_for(self, ssh: SSHClient, app: GitLabConfig, rem: dict[str, Any], ctx: ProviderContext, store: Any = None) -> None:
        if not rem.get("quiesce_active"):
            return
        failed = []
        for s in rem.get("quiesced") or []:
            if s not in QUIESCE_SERVICES:
                continue
            r = ssh.exec(Target(app).container_argv("gitlab-ctl", "start", s), check=False, timeout=300)
            if not r.ok:
                failed.append(s)
        if failed:
            ctx.warn(f"maintenance mode: could not restart {', '.join(failed)}: check GitLab immediately")
            return
        if store is not None:
            store.merge("remote", quiesce_active=False)
        ctx.log("INFO", "maintenance mode ended: services restored")

    def validate_reuse(self, ctx: ProviderContext, stage: str, record: dict[str, Any]) -> bool:
        app: GitLabConfig = ctx.app
        rem = ctx.store.get()["remote"]
        try:
            if stage == "generate":
                path = rem.get("container_artifact")
                if not path:
                    return False
                r = ctx.ssh.exec(Target(app).container_argv("stat", "-c", "%s", path), check=False, timeout=60)
                return r.ok and r.stdout.strip().isdigit() and int(r.stdout.strip()) == int((record.get("detail") or {}).get("size", -1))
            if stage in ("artifacts", "config"):
                arts = [a for a in ctx.store.get()["artifacts"] if (a["kind"] == "application_archive") == (stage == "artifacts")]
                if not arts:
                    return stage == "config" and not app.include_config
                for a in arts:
                    r = ctx.ssh.exec_shell(f"stat -c %s {shlex.quote(a['remote_dir'] + '/' + a['remote_name'])}", check=False, timeout=30)
                    if not r.ok or r.stdout.strip() != str(a["size"]):
                        return False
                return True
        except CommandError:
            return False
        return True

    # ------------------------------------------------------------------------------------------------ artifacts
    def discover_artifacts(self, ctx: ProviderContext) -> list[RemoteArtifact]:
        app: GitLabConfig = ctx.app
        ssh, store = ctx.ssh, ctx.store
        rem = store.get()["remote"]
        path = rem.get("container_artifact")
        name = backup_name(ctx.execution_id)
        expect = f"{app.backup_path.rstrip('/')}/{name}{ARTIFACT_SUFFIX}"
        if path != expect:
            raise StageError(f"artifact identity mismatch: recorded {path!r}, expected {expect!r}", "artifact_identity")
        target = Target(app)
        sizes = []
        for i in range(2):  # the archive must be complete and no longer growing
            r = ssh.exec(target.container_argv("stat", "-c", "%s", path), timeout=60)
            sizes.append(int(r.stdout.strip() or 0))
            if i == 0:
                sleep(3)
        if sizes[0] != sizes[1] or sizes[0] <= 0:
            raise TransientStageError(f"archive size is not stable ({sizes}): the generation may not be finished")
        size = sizes[0]
        cid = remote.resolve_container(ssh, app)
        host_path = self._host_path(ssh, cid, path)
        if host_path:
            sha = self._sha(ssh, host_path)
            ctx.log("INFO", f"archive {size} bytes readable in place at {host_path}; sha256 {sha[:16]}...")
            art = RemoteArtifact("gitlab-backup.tar", "application_archive", str(Path(host_path).parent), Path(host_path).name, size, sha, {"access": "host_path", "container_path": path})
        else:
            staged = f"{ctx.remote_dir}/gitlab-backup.tar"
            have = ssh.exec_shell(f"stat -c %s {shlex.quote(staged)} 2>/dev/null", check=False, timeout=30)
            if not (have.ok and have.stdout.strip() == str(size)):
                ctx.log("INFO", f"archive is not readable in place by the SSH user: copying {size} bytes with docker cp into {ctx.remote_dir}")
                ssh.exec_shell(f"umask 077; rm -f -- {shlex.quote(staged)}; docker cp {shlex.quote(cid)}:{shlex.quote(path)} {shlex.quote(staged)}", timeout=app.transfer_timeout_seconds)
            got = int(ssh.exec_shell(f"stat -c %s {shlex.quote(staged)}", timeout=30).stdout.strip() or 0)
            if got != size:
                raise TransientStageError(f"docker cp produced {got} bytes, expected {size}")
            sha = self._sha(ssh, staged)
            art = RemoteArtifact("gitlab-backup.tar", "application_archive", ctx.remote_dir, "gitlab-backup.tar", size, sha, {"access": "docker_cp", "container_path": path})
        store.merge("remote", artifact=art.as_dict())
        return [art]

    def _host_path(self, ssh: SSHClient, cid: str, container_path: str) -> str | None:
        raw = json.loads(ssh.exec(["docker", "inspect", "--type", "container", cid], timeout=60).stdout)[0]
        best: tuple[int, str] | None = None
        for m in raw.get("Mounts") or []:
            dest = str(m.get("Destination") or "").rstrip("/")
            if m.get("Type") == "bind" and dest and (container_path == dest or container_path.startswith(dest + "/")):
                if best is None or len(dest) > best[0]:
                    best = (len(dest), str(m["Source"]).rstrip("/") + container_path[len(dest):])
        if not best or ".." in best[1].split("/") or not best[1].startswith("/"):
            return None
        return best[1] if ssh.exec_shell(f"test -f {shlex.quote(best[1])} && test -r {shlex.quote(best[1])}", check=False, timeout=30).ok else None

    @staticmethod
    def _sha(ssh: SSHClient, path: str) -> str:
        script = f"if command -v ionice >/dev/null 2>&1; then nice -n 10 ionice -c2 -n7 sha256sum -- {shlex.quote(path)}; else nice -n 10 sha256sum -- {shlex.quote(path)}; fi"
        r = ssh.exec_shell(script, timeout=24 * 3600)
        sha = r.stdout.split()[0] if r.stdout.split() else ""
        if not re.fullmatch(r"[0-9a-f]{64}", sha):
            raise CommandError(f"could not checksum {path}")
        return sha

    # ------------------------------------------------------------------------------------------------ configuration
    def capture_configuration(self, ctx: ProviderContext) -> list[RemoteArtifact]:
        app: GitLabConfig = ctx.app
        if not app.include_config:
            return []
        ssh = ctx.ssh
        target = Target(app)
        cid = remote.resolve_container(ssh, app)
        arts: list[RemoteArtifact] = []

        def finish(fname: str, kind_meta: dict[str, Any]) -> RemoteArtifact:
            p = f"{ctx.remote_dir}/{fname}"
            size = int(ssh.exec_shell(f"stat -c %s {shlex.quote(p)}", timeout=30).stdout.strip() or 0)
            if size <= 0:
                raise StageError(f"{fname} is empty", "config_empty")
            return RemoteArtifact(fname, "configuration", ctx.remote_dir, fname, size, self._sha(ssh, p), {"sensitive": True, **kind_meta})

        cfg_tar = f"{ctx.remote_dir}/gitlab-config.tar"
        argv = target.container_argv("tar", "-C", app.config_path, "--exclude=./config_backup", "-cf", "-", ".")
        ssh.exec_shell(f"umask 077; {' '.join(shlex.quote(a) for a in argv)} > {shlex.quote(cfg_tar)}", timeout=600)
        arts.append(finish("gitlab-config.tar", {"what": "container configuration directory", "path": app.config_path}))
        inspect_file = f"{ctx.remote_dir}/container-inspect.json"
        ssh.exec_shell(f"umask 077; docker inspect --type container {shlex.quote(cid)} > {shlex.quote(inspect_file)}", timeout=120)
        arts.append(finish("container-inspect.json", {"what": "docker inspect output (image, mounts, environment)"}))
        if app.extra_files:
            rel = [p.lstrip("/") for p in app.extra_files]
            ssh.exec_shell(f"umask 077; tar -C / -cf {shlex.quote(ctx.remote_dir)}/host-files.tar -- {' '.join(shlex.quote(r) for r in rel)}", timeout=300)
            arts.append(finish("host-files.tar", {"what": "compose / environment files", "paths": list(app.extra_files)}))
        return arts

    # ------------------------------------------------------------------------------------------------ verification
    def verify(self, ctx: ProviderContext, local: dict[str, Path]) -> VerificationReport:
        app: GitLabConfig = ctx.app
        info = ctx.store.get()["info"]
        rep = VerificationReport(structure_ok=True)
        arch = local.get("gitlab-backup.tar")
        if arch is None:
            rep.structure_ok = False
            rep.failures.append("the GitLab backup archive is missing")
            return rep
        a = verify.verify_application_archive(arch, list(app.skip), info.get("version"), ctx.job.should_cancel)
        rep.checks += a.checks
        rep.failures += a.failures
        rep.facts.update(a.facts)
        rep.structure_ok = a.structure_ok
        cfg_path = local.get("gitlab-config.tar")
        coverage: dict[str, Any] = {"included": app.include_config, "complete": False, "items": {}}
        if cfg_path is not None:
            c, items = verify.verify_config_archive(cfg_path, ctx.job.should_cancel)
            rep.checks += c.checks
            if not c.structure_ok:
                rep.structure_ok = False
                rep.failures += c.failures
            coverage["items"] = items
            coverage["complete"] = bool(items.get("gitlab.rb") and items.get("gitlab-secrets.json"))
            if not items.get("gitlab-secrets.json"):
                coverage["missing"] = coverage.get("missing", []) + ["gitlab-secrets.json"]
            if not items.get("gitlab.rb"):
                coverage["missing"] = coverage.get("missing", []) + ["gitlab.rb"]
        elif app.include_config:
            coverage["missing"] = ["gitlab.rb", "gitlab-secrets.json"]
        coverage["extra_files"] = list(app.extra_files)
        rep.facts["configuration_coverage"] = coverage
        return rep

    # ------------------------------------------------------------------------------------------------ manifest data
    def describe(self, ctx: ProviderContext) -> dict[str, Any]:
        app: GitLabConfig = ctx.app
        st = ctx.store.get()
        info = st["info"]
        quiesced = bool(st["remote"].get("quiesced")) and not st["remote"].get("quiesce_active")
        rec = {
            "name": "GitLab", "version": info.get("version"), "edition": info.get("edition"), "deployment_type": app.deployment, "container": info.get("container_name"),
            "image": info.get("image"),
        }
        deps = config_scan.external_dependencies(info.get("settings") or {}, list(app.skip), info.get("runners_detected") or [])
        for d in deps:
            if d["id"] in app.acknowledged_dependencies:
                d["acknowledged"] = True
        facts = (info.get("verification") or {}).get("facts") or {}
        binfo = facts.get("backup_information") or {}
        rec = {**rec, "backup_version": binfo.get("gitlab_version"), "backup_created_at": binfo.get("backup_created_at")}
        return {
            "application": rec,
            "manifest_extra": {
                "configuration_coverage": facts.get("configuration_coverage") or {},
                "recovery_inventory": {"before": info.get("inventory_before") or {}, "after": info.get("inventory_after") or {}},
                "skipped_components": list(app.skip),
            },
            "consistency_class": (ConsistencyClass.APPLICATION_QUIESCED if (app.consistency == "quiesce_workers" and quiesced) else ConsistencyClass.APPLICATION_NATIVE).value,
            "atomic_snapshot": False,
            "external_dependencies": deps,
            "skipped_components": list(app.skip),
            "recovery_requirements": [
                f"Restore into a GitLab {info.get('edition') or ''} instance of the exact same version ({info.get('version') or 'see backup_information.yml'}).",
                "Restore gitlab.rb and gitlab-secrets.json from the configuration archive before running gitlab-backup restore.",
                "Recreate or restore the external dependencies listed in this manifest; they are not part of the archive.",
            ],
        }

    # ------------------------------------------------------------------------------------------------ cleanup
    def cleanup(self, ctx: ProviderContext, *, committed: bool) -> None:
        app: GitLabConfig = ctx.app
        try:
            self._end_quiesce(ctx, "")
        except Exception as e:  # noqa: BLE001
            ctx.warn(f"could not end maintenance mode: {type(e).__name__}: {e}")
        if not committed:
            return
        cid = remote.resolve_container(ctx.ssh, app)
        name = backup_name(ctx.execution_id)
        if app.remove_remote_artifact:
            self._remove_artifact(ctx.ssh, app, cid, name)
        remote.remove_exec_dir(ctx.ssh, ctx.remote_dir)
        ctx.store.mark("completed", remote_cleaned=True)

    def _remove_artifact(self, ssh: SSHClient, app: GitLabConfig, cid: str, name: str) -> None:
        path = f"{app.backup_path.rstrip('/')}/{name}{ARTIFACT_SUFFIX}"
        if not _ARTIFACT_RE.match(path):
            raise ValueError(f"refusing to delete unexpected path {path!r}")
        ssh.exec(Target(app).container_argv("rm", "-f", "--", path), check=False, timeout=120)

    def _remove_remote(self, ssh: SSHClient, app: GitLabConfig, cid: str, exec_dir: str, name: str) -> None:
        """Leftovers of an execution that did NOT reach durable storage: only our private execution directory goes. The archive inside
        GitLab's own backup directory is kept (it may be the only copy of that backup) and expires with GitLab's backup_keep_time."""
        remote.remove_exec_dir(ssh, exec_dir)


def _estimate_need(source_id: str, app: GitLabConfig) -> int:
    from sqlalchemy import select

    from ....core.db import session_scope
    from ....models import Snapshot

    with session_scope() as s:
        last = s.scalar(select(Snapshot.logical_size).where(Snapshot.source_id == source_id, Snapshot.status != "expired").order_by(Snapshot.created_at.desc()))
    return int((last or 0) * 1.3)


__all__ = ["GitLabProvider"]

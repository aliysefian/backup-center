"""GitLabProvider.create_backup reconciliation: the host state decides what happens; an unknown state never starts a second backup."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest

from backup_center.core.config import SourceConfig
from backup_center.core.db import session_scope
from backup_center.providers.application.base import ProviderContext
from backup_center.providers.application.gitlab import provider as gp
from backup_center.providers.application.gitlab import remote
from backup_center.providers.application.stages import ExecutionStore, RemoteStateUnknown
from backup_center.providers.proc import CommandError
from backup_center.services.sources import upsert_source

EXEC = "12345678-1234-1234-1234-123456789abc"
NAME = remote.backup_name(EXEC)
SSH = {"host": "gl.example.com", "username": "ali", "private_key_path": "/tmp/k", "known_hosts_path": "/tmp/kh"}  # noqa: S108


class Clock:
    def __init__(self):
        self.t = datetime(2026, 12, 18, 3, 0, tzinfo=UTC)

    def now(self):
        return self.t

    def sleep(self, s):
        self.t += timedelta(seconds=s)


class Host:
    """Scripted production host: a sequence of probe answers and what launching does."""

    def __init__(self, probes, *, launch="started", launch_error=None, container_procs=None, artifact_size=4096):
        self.probes = list(probes)
        self.last = self.probes[-1]
        self.launches = 0
        self.removed: list[str] = []
        self.launch_result, self.launch_error = launch, launch_error
        self.container_procs = container_procs or []  # list of answers for successive `docker top` calls (the last one repeats)
        self.archive_complete = False
        self.artifact_size = artifact_size
        self.log = "Dumping database ... done\n"
        self.stopped: list[str] = []
        self.started: list[str] = []

    def probe(self, ssh, exec_dir, name):
        if self.probes:
            self.last = self.probes.pop(0)
        return self.last

    def launch(self, ssh, argv, exec_dir, lock, **kw):
        self.launches += 1
        assert "BACKUP=" + NAME in argv and argv[:3] == ["docker", "exec", "gitlab"]
        if self.launch_error:
            raise self.launch_error
        return self.launch_result


@pytest.fixture()
def gx(env, monkeypatch):
    clock = Clock()
    monkeypatch.setattr(gp, "now", clock.now)
    monkeypatch.setattr(gp, "sleep", clock.sleep)
    cfg = SourceConfig.model_validate({"id": "gitlab", "name": "GitLab", "ssh": SSH, "application": {"type": "gitlab", "container": "gitlab", "backup_timeout_seconds": 600}})
    with session_scope() as s:
        upsert_source(s, cfg, "t")
    store = ExecutionStore(EXEC, EXEC, "gitlab", "gitlab")
    store.load_or_create()

    class Ssh:
        def __init__(self):
            self.cmds: list[list[str]] = []

        def exec(self, argv, **kw):
            self.cmds.append(list(argv))
            tail = argv[3:]
            if tail[:1] == ["stat"]:
                return SimpleNamespace(ok=True, stdout=f"{host_ref[0].artifact_size}\n", returncode=0, tail=lambda n=0: "")
            if tail[:2] == ["gitlab-ctl", "status"]:
                return SimpleNamespace(ok=True, stdout="run: puma: (pid 1) 10s\n", returncode=0, tail=lambda n=0: "")
            if tail[:2] == ["gitlab-ctl", "stop"]:
                host_ref[0].stopped.append(tail[2])
            if tail[:2] == ["gitlab-ctl", "start"]:
                host_ref[0].started.append(tail[2])
            if tail[:1] == ["rm"]:
                host_ref[0].removed.append(tail[-1])
            return SimpleNamespace(ok=True, stdout="", returncode=0, tail=lambda n=0: "")

        def exec_shell(self, script, **kw):
            self.cmds.append([script])
            ok = host_ref[0].archive_complete if " tar -tf " in script else True
            return SimpleNamespace(ok=ok, stdout="", returncode=0 if ok else 2, tail=lambda n=0: "")

    host_ref: list[Host] = []

    def make(host: Host, **app):
        host_ref[:] = [host]
        c = cfg.model_copy(update={"application": cfg.application.model_copy(update=app)}) if app else cfg
        monkeypatch.setattr(remote, "probe", host.probe)
        monkeypatch.setattr(remote, "launch_generation", host.launch)
        def runs(ssh, cid, needle=None):
            seq = host.container_procs
            return (seq.pop(0) if len(seq) > 1 else seq[0]) if seq else []

        monkeypatch.setattr(remote, "container_runs", runs)
        monkeypatch.setattr(remote, "tail_log", lambda ssh, d, n=15: host.log)
        monkeypatch.setattr(remote, "resolve_container", lambda ssh, a: "gitlab")
        job = SimpleNamespace(check_cancel=lambda: None, log=lambda *a, **k: None, warn=lambda m: warnings.append(m))
        warnings: list[str] = []
        ssh = Ssh()
        ctx = ProviderContext(job=job, cfg=c, app=c.application, ssh=ssh, store=store, settings=None, execution_id=EXEC, job_dir=None, remote_dir=f"/var/tmp/bc-{EXEC}")  # type: ignore[arg-type]
        return ctx, ssh, warnings

    return SimpleNamespace(make=make, store=store, clock=clock)


P = gp.GitLabProvider()


def test_fresh_execution_launches_once_and_waits(gx):
    host = Host([{"state": "nostart"}, {"state": "running"}, {"state": "running"}, {"state": "finished", "exit_code": 0}])
    ctx, _, _ = gx.make(host)
    out = P.create_backup(ctx)
    assert host.launches == 1 and out["exit_code"] == 0 and out["container_artifact"].endswith(f"/{NAME}_gitlab_backup.tar")
    assert gx.store.get()["remote"]["generation_runs"] == 1


def test_already_running_is_never_started_again(gx):
    """The SSH link was lost mid-generation, a retry finds the remote process alive: it waits for it."""
    host = Host([{"state": "running"}, {"state": "running"}, {"state": "finished", "exit_code": 0}])
    ctx, _, _ = gx.make(host)
    P.create_backup(ctx)
    assert host.launches == 0


def test_finished_while_disconnected_is_reused(gx):
    host = Host([{"state": "finished", "exit_code": 0}])
    ctx, _, _ = gx.make(host)
    P.create_backup(ctx)
    assert host.launches == 0


def test_failed_generation_is_reported_with_hint_and_not_retried(gx):
    host = Host([{"state": "nostart"}, {"state": "finished", "exit_code": 1}])
    host.log = "tar: ./repositories/x: file changed as we read it\n"
    ctx, _, _ = gx.make(host)
    with pytest.raises(gp.GitLabBackupFailed) as e:
        P.create_backup(ctx)
    assert "strategy: copy" in str(e.value) and host.launches == 1


def test_dead_process_with_complete_archive_is_reused_not_regenerated(gx):
    host = Host([{"state": "dead"}])
    host.archive_complete = True
    ctx, _, warnings = gx.make(host)
    out = P.create_backup(ctx)
    assert host.launches == 0 and out["exit_code"] is None and any("relying on archive verification" in w for w in warnings)


def test_killed_docker_client_while_gitlab_keeps_running_is_followed(gx):
    """The wrapper reports exit 137 (docker client killed / SSH lost) but the backup process is still alive in the container."""
    host = Host([{"state": "finished", "exit_code": 137}, {"state": "finished", "exit_code": 137}])
    host.container_procs = [["pid 77 rake gitlab:backup:create BACKUP=" + NAME], ["pid 77 rake gitlab:backup:create BACKUP=" + NAME], []]
    host.archive_complete = True
    ctx, _, warnings = gx.make(host)
    P.create_backup(ctx)
    assert host.launches == 0 and any("exit code 137" in w for w in warnings)


def test_killed_docker_client_without_archive_is_a_failure(gx):
    host = Host([{"state": "finished", "exit_code": 137}])
    ctx, _, _ = gx.make(host)
    with pytest.raises(gp.GitLabBackupFailed):
        P.create_backup(ctx)
    assert host.launches == 0


def test_dead_process_removes_partial_archive_then_regenerates(gx):
    host = Host([{"state": "dead"}, {"state": "running"}, {"state": "finished", "exit_code": 0}])
    ctx, _, warnings = gx.make(host)
    P.create_backup(ctx)
    assert host.launches == 1 and any(r.endswith(f"{NAME}_gitlab_backup.tar") for r in host.removed)
    assert gx.store.get()["remote"]["generation_runs"] == 1 and any("generated again" in w for w in warnings)


def test_unconfirmed_launch_never_starts_a_second_backup(gx):
    """SSH dropped while starting: the host may or may not have started it. Within the grace period we wait; afterwards the state is
    unknown and the run stops instead of risking two concurrent GitLab backups."""
    host = Host([{"state": "nostart"}], launch_error=CommandError("connection reset", transient=True))
    ctx, _, _ = gx.make(host)
    with pytest.raises(RemoteStateUnknown):
        P.create_backup(ctx)
    assert host.launches == 1


def test_unconfirmed_launch_that_did_start_is_followed(gx):
    host = Host([{"state": "nostart"}, {"state": "running"}, {"state": "finished", "exit_code": 0}], launch_error=CommandError("connection reset", transient=True))
    ctx, _, _ = gx.make(host)
    P.create_backup(ctx)
    assert host.launches == 1


def test_crash_between_attempts_waits_out_the_grace_period_before_relaunch(gx):
    """Attempt 1 recorded the launch request and died. Attempt 2 sees nothing on the host: it must not relaunch before the grace period."""
    gx.store.merge("remote", launch_requested_at=gx.clock.now().isoformat())
    host = Host([{"state": "nostart"}] * 3 + [{"state": "nostart"}] * 20, launch="started")
    host.probes += [{"state": "running"}, {"state": "finished", "exit_code": 0}]
    ctx, _, _ = gx.make(host)
    t0 = gx.clock.now()
    P.create_backup(ctx)
    assert host.launches == 1 and (gx.clock.now() - t0).total_seconds() >= gp.NOSTART_GRACE_SECONDS - 10


def test_remote_lock_held_by_someone_else(gx):
    host = Host([{"state": "nostart"}, {"state": "nostart"}], launch="locked")
    ctx, _, _ = gx.make(host)
    with pytest.raises(gp.RemoteBackupActive):
        P.create_backup(ctx)


def test_timeout_leaves_the_generation_running(gx):
    host = Host([{"state": "running"}])
    gx.store.merge("remote", launched_at=gx.clock.now().isoformat())
    ctx, _, _ = gx.make(host, backup_timeout_seconds=300)
    with pytest.raises(gp.GitLabBackupFailed) as e:
        P.create_backup(ctx)
    assert "left running" in str(e.value) and host.launches == 0 and not host.removed


def test_exit_zero_without_archive_is_an_error(gx):
    host = Host([{"state": "nostart"}, {"state": "finished", "exit_code": 0}], artifact_size=0)
    ctx, _, _ = gx.make(host)
    with pytest.raises(gp.GitLabBackupFailed):
        P.create_backup(ctx)


def test_maintenance_mode_always_restores_workers(gx):
    # a failure while waiting (here: the time limit) leaves the crash-safe marker; the runner's failure path restores the services
    host = Host([{"state": "nostart"}, {"state": "running"}])
    ctx, _, warnings = gx.make(host, consistency="quiesce_workers", backup_timeout_seconds=300)
    with pytest.raises(gp.GitLabBackupFailed):
        P.create_backup(ctx)
    assert host.stopped == ["puma", "sidekiq"] and gx.store.get()["remote"]["quiesce_active"] is True
    P.cleanup(ctx, committed=False)
    assert host.started == ["puma", "sidekiq"] and gx.store.get()["remote"]["quiesce_active"] is False
    P.cleanup(ctx, committed=False)  # idempotent
    assert host.started == ["puma", "sidekiq"]
    assert any("maintenance mode" in w for w in warnings)


def test_maintenance_mode_ends_as_soon_as_generation_ends(gx):
    host = Host([{"state": "nostart"}, {"state": "running"}, {"state": "finished", "exit_code": 0}])
    ctx, _, _ = gx.make(host, consistency="quiesce_workers")
    P.create_backup(ctx)
    assert host.started == ["puma", "sidekiq"]  # restored before transfer starts, not at the end of the whole job
    assert P.describe(ctx)["consistency_class"] == "APPLICATION_QUIESCED"


def test_without_maintenance_mode_nothing_is_stopped_and_class_is_native(gx):
    host = Host([{"state": "nostart"}, {"state": "finished", "exit_code": 0}])
    ctx, _, _ = gx.make(host)
    P.create_backup(ctx)
    assert host.stopped == [] and P.describe(ctx)["consistency_class"] == "APPLICATION_NATIVE" and P.describe(ctx)["atomic_snapshot"] is False


def test_artifact_identity_is_enforced(gx):
    host = Host([{"state": "finished", "exit_code": 0}])
    ctx, _, _ = gx.make(host)
    gx.store.merge("remote", container_artifact="/var/opt/gitlab/backups/1700000000_2026_12_18_17.5.2_gitlab_backup.tar")  # someone else's, newer archive
    with pytest.raises(Exception) as e:
        P.discover_artifacts(ctx)
    assert "identity" in str(e.value)


def test_removal_only_touches_our_named_archive(gx):
    host = Host([{"state": "finished", "exit_code": 0}])
    ctx, _, _ = gx.make(host)
    with pytest.raises(ValueError):
        P._remove_artifact(ctx.ssh, ctx.app, "gitlab", "x; rm -rf /")

"""Real Docker integration of the GitLab provider against a *stand-in* GitLab container (BC_DOCKER_TESTS=1).

The container is a small Alpine image (redis:7-alpine, already common on dev hosts) with a fake `gitlab-backup`, `gitlab-ctl`,
`gitlab.rb` and VERSION file. It exercises the real docker exec / docker cp / docker top / flock / detached-process code paths with
a real shell, but it is NOT GitLab: it does not prove that GitLab's own tooling behaves the same (see docs, end-to-end test plan).
Nothing here touches existing containers; everything is created with a unique name and removed afterwards.
"""

from __future__ import annotations

import os
import shlex
import subprocess
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from backup_center.core.config import SourceConfig
from backup_center.core.db import session_scope
from backup_center.models import ApplicationExecution, Snapshot
from backup_center.providers.application import runner as app_runner
from backup_center.providers.application.gitlab import provider as gp
from backup_center.providers.application.gitlab import remote
from backup_center.providers.application.gitlab.provider import GitLabProvider
from backup_center.providers.proc import CommandError, run
from backup_center.services import jobs as jobsvc
from backup_center.services.sources import upsert_source
from backup_center.worker.context import JobContext

pytestmark = pytest.mark.skipif(os.environ.get("BC_DOCKER_TESTS") != "1", reason="set BC_DOCKER_TESTS=1 to run the Docker integration tests")
IMAGE = os.environ.get("BC_DOCKER_TEST_IMAGE", "redis:7-alpine")

FAKE_BACKUP = r"""#!/bin/sh
[ "$1" = create ] || exit 2
for a in "$@"; do case "$a" in BACKUP=*) name="${a#BACKUP=}";; SKIP=*) skip="${a#SKIP=}";; esac; done
d=/var/opt/gitlab/backups; w=$(mktemp -d)
mkdir -p "$w/db" "$w/repositories"
printf ':gitlab_version: 17.5.2\n:backup_created_at: 2026-12-18 03:00:00 UTC\n:skipped: %s\n' "$skip" > "$w/backup_information.yml"
echo dump | gzip > "$w/db/database.sql.gz"; echo bundle > "$w/repositories/a.bundle"
echo "gitlab-backup: generating $name"
sleep "${FAKE_BACKUP_SECONDS:-3}"
tar -C "$w" -cf "$d/${name}_gitlab_backup.tar" backup_information.yml db repositories
echo "done"
"""
FAKE_CTL = '#!/bin/sh\ncase "$1" in status) echo "run: $2: (pid 1) 5s";; esac\nexit 0\n'
GITLAB_RB = "external_url 'https://git.example.test'\nredis['enable'] = false\n"


class LocalSSH:
    should_cancel = None

    def exec_shell(self, script, *, stdin=None, timeout=120, check=True, on_line=None, capture_stdout=True):
        res = run(["sh", "-c", script], input_data=stdin, timeout=timeout)
        if check and not res.ok:
            raise CommandError(f"failed (exit {res.returncode}): {res.tail()}", res)
        return res

    def exec(self, argv, **kw):
        return self.exec_shell(" ".join(shlex.quote(a) for a in argv), **kw)

    def check_connection(self):
        return None


def docker(*args: str, check: bool = True) -> str:
    r = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=120)  # noqa: S603, S607
    if check and r.returncode:
        raise RuntimeError(f"docker {' '.join(args)}: {r.stderr}")
    return r.stdout


@pytest.fixture()
def fake_gitlab(tmp_path):
    if subprocess.run(["docker", "info"], capture_output=True).returncode:  # noqa: S603, S607
        pytest.skip("docker is not available")
    if subprocess.run(["docker", "image", "inspect", IMAGE], capture_output=True).returncode:  # noqa: S603, S607
        pytest.skip(f"image {IMAGE} is not present (it is never pulled by the tests)")
    name = f"bc-test-gitlab-{uuid.uuid4().hex[:8]}"
    docker("run", "-d", "--name", name, "-e", "FAKE_BACKUP_SECONDS=3", "--entrypoint", "sleep", IMAGE, "3600")
    try:
        for path, content, mode in (("/usr/local/bin/gitlab-backup", FAKE_BACKUP, "755"), ("/usr/local/bin/gitlab-ctl", FAKE_CTL, "755"),
                                    ("/etc/gitlab/gitlab.rb", GITLAB_RB, "600"), ("/etc/gitlab/gitlab-secrets.json", '{"secret":"s3cr3t-value"}', "600"),
                                    ("/etc/gitlab/ssl/git.example.test.crt", "CERT", "644"),
                                    ("/opt/gitlab/embedded/service/gitlab-rails/VERSION", "17.5.2\n", "644")):
            p = subprocess.run(["docker", "exec", "-i", name, "sh", "-c", f"mkdir -p {shlex.quote(os.path.dirname(path))} && cat > {shlex.quote(path)} && chmod {mode} {shlex.quote(path)}"],  # noqa: S603, S607
                               input=content, text=True, capture_output=True)
            assert p.returncode == 0, p.stderr
        docker("exec", name, "mkdir", "-p", "/var/opt/gitlab/backups")
        yield name
    finally:
        subprocess.run(["docker", "rm", "-f", name], capture_output=True)  # noqa: S603, S607


def make_cfg(name: str, tmp_path: Path, **app) -> SourceConfig:
    return SourceConfig.model_validate({
        "id": "gitlab", "name": "GitLab", "ssh": {"host": "localhost", "username": "ali", "private_key_path": "/tmp/k", "known_hosts_path": "/tmp/kh", "remote_tmp_dir": str(tmp_path)},  # noqa: S108
        "application": {"type": "gitlab", "container": name, "stage_retry_attempts": 2, "stage_retry_base_seconds": 1, **app},
    })


def test_discovery_reads_the_installation(fake_gitlab):
    # the stand-in image is not named gitlab/gitlab-ce, so discover through the inspect path directly
    from backup_center.providers.application.gitlab import discovery

    info = discovery.inspect_installation(LocalSSH(), {"id": fake_gitlab, "name": fake_gitlab, "image": IMAGE, "state": "running"}, ["gitlab-runner-1"])
    assert info["version"] == "17.5.2" and info["backup_path"] == "/var/opt/gitlab/backups" and info["state"] == "running"
    assert info["disk"]["free_bytes"] > 0 and info["suggested_config"]["container"] == fake_gitlab
    ids = {d["id"] for d in info["external_dependencies"]}
    assert "external-redis" in ids and any(i.startswith("runner-") for i in ids)
    assert "s3cr3t-value" not in repr(info)


def test_preflight_reports_missing_pieces(fake_gitlab, env, tmp_path):
    cfg = make_cfg(fake_gitlab, tmp_path)
    checks = GitLabProvider().preflight(LocalSSH(), cfg, env)
    by = {c.name: c for c in checks}
    assert by["gitlab container running"].ok and by["backup command gitlab-backup"].ok and by[f"backup directory {cfg.application.backup_path}"].ok
    assert by["no other GitLab backup running"].ok and by["gitlab-secrets.json readable"].ok
    bad = GitLabProvider().preflight(LocalSSH(), make_cfg("bc-test-does-not-exist", tmp_path), env)
    assert any(c.name == "gitlab container" and not c.ok for c in bad)


@pytest.fixture()
def full(fake_gitlab, env, tmp_path, monkeypatch):
    from backup_center.core import config

    monkeypatch.setenv("BC_STORAGE_MODE", "filesystem")
    config.reset_settings_cache()
    cfg = make_cfg(fake_gitlab, tmp_path)
    with session_scope() as s:
        upsert_source(s, cfg, "t")
    monkeypatch.setattr(app_runner, "SSHClient", lambda ssh_cfg, should_cancel=None: LocalSSH())

    def local_pull(ssh, remote_dir, names, dest, *, should_cancel=None, on_progress=None, total=None, timeout=None, bwlimit_kbps=None):
        dest.mkdir(parents=True, exist_ok=True)
        for n in names:
            subprocess.run(["cp", str(Path(remote_dir) / n), str(dest / n)], check=True)  # noqa: S603, S607

    monkeypatch.setattr(app_runner.rsync, "pull_files", local_pull)
    monkeypatch.setattr(gp, "POLL_SECONDS", 1)
    return cfg


def claim(cfg):
    from backup_center.core.config import get_settings

    with session_scope() as s:
        jid = jobsvc.enqueue(s, cfg.id).id
    assert jobsvc.claim_next("w1") == jid
    return JobContext(jid, "w1", get_settings(), cfg, 1)


def test_full_backup_against_docker(full, fake_gitlab):
    ctx = claim(full)
    final = app_runner.execute_application_backup(ctx)
    assert final in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
    with session_scope() as s:
        snap = s.scalar(select(Snapshot).where(Snapshot.job_id == ctx.job_id))
        assert snap.consistency_class == "APPLICATION_NATIVE" and snap.verification_class == "STRUCTURE_VERIFIED"
        assert snap.application["version"] == "17.5.2" and snap.application["backup_version"] == "17.5.2"
        ex = s.get(ApplicationExecution, ctx.job_id)
        assert ex.remote_cleaned and ex.remote["generation_runs"] == 1
    # the generated archive was removed from the container only after durable storage, and the execution directory is gone
    name = remote.backup_name(ctx.job_id)
    assert subprocess.run(["docker", "exec", fake_gitlab, "test", "-e", f"/var/opt/gitlab/backups/{name}_gitlab_backup.tar"]).returncode != 0  # noqa: S603, S607
    assert not (Path(full.ssh.remote_tmp_dir) / f"bc-{ctx.job_id}").exists()


def test_worker_restart_during_generation_does_not_start_a_second_backup(full, fake_gitlab):
    """Kill the detached wrapper's SSH-equivalent mid-generation: the in-container process continues; the next attempt follows it."""
    docker("rm", "-f", fake_gitlab)  # recreate with a longer fake backup so there is time to interrupt
    docker("run", "-d", "--name", fake_gitlab, "-e", "FAKE_BACKUP_SECONDS=8", "--entrypoint", "sleep", IMAGE, "3600")
    for path, content, mode in (("/usr/local/bin/gitlab-backup", FAKE_BACKUP, "755"), ("/etc/gitlab/gitlab.rb", GITLAB_RB, "600"), ("/etc/gitlab/gitlab-secrets.json", "{}", "600")):
        subprocess.run(["docker", "exec", "-i", fake_gitlab, "sh", "-c", f"mkdir -p {shlex.quote(os.path.dirname(path))} && cat > {shlex.quote(path)} && chmod {mode} {shlex.quote(path)}"], input=content, text=True, check=True)  # noqa: S603, S607
    docker("exec", fake_gitlab, "mkdir", "-p", "/var/opt/gitlab/backups")
    ctx = claim(full)
    ssh = LocalSSH()
    p = GitLabProvider()
    from backup_center.providers.application.base import ProviderContext
    from backup_center.providers.application.stages import ExecutionStore

    store = ExecutionStore(ctx.job_id, ctx.job_id, "gitlab", "gitlab")
    store.load_or_create()
    pctx = ProviderContext(job=ctx, cfg=full, app=full.application, ssh=ssh, store=store, settings=ctx.settings, execution_id=ctx.job_id, job_dir=Path("/nonexistent"), remote_dir=f"{full.ssh.remote_tmp_dir}/bc-{ctx.job_id}")
    p.prepare(pctx)
    cid = remote.resolve_container(ssh, full.application)
    argv = remote.generation_argv(remote.Target(full.application), remote.backup_name(ctx.job_id))
    store.merge("remote", launch_requested_at=gp.now().isoformat())
    assert remote.launch_generation(ssh, argv, pctx.remote_dir, remote.lock_path(full.ssh.remote_tmp_dir, "gitlab")) == "started"
    store.merge("remote", launched_at=gp.now().isoformat(), generation_runs=1)
    # "worker dies and SSH drops": kill the wrapper shell and the docker client; the process inside the container keeps running
    pid = int(Path(pctx.remote_dir, "pid").read_text())
    subprocess.run(["pkill", "-9", "-P", str(pid)], check=False)  # noqa: S603, S607
    subprocess.run(["kill", "-9", str(pid)], check=False)  # noqa: S603, S607
    time.sleep(1)
    st = remote.probe(ssh, pctx.remote_dir, remote.backup_name(ctx.job_id))
    assert st["state"] == "dead"  # the host-side wrapper is gone, no exit file...
    assert remote.container_runs(ssh, cid, remote.backup_name(ctx.job_id))  # ...but the application backup is still running in the container
    # new worker attempt: must follow the running generation instead of starting a second one
    t0 = time.monotonic()
    out = p.create_backup(pctx)
    assert time.monotonic() - t0 < 30 and out["size"] > 0
    runs = int(docker("exec", fake_gitlab, "sh", "-c", "ls /var/opt/gitlab/backups | wc -l").strip())
    assert runs == 1
    assert store.get()["remote"]["generation_runs"] == 1

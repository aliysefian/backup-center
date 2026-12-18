"""Level 3 restore verification orchestration against a stand-in GitLab image (BC_DOCKER_TESTS=1).

The image is built locally FROM an Alpine image that is already present and contains scripts that imitate the few GitLab commands the
verification uses (gitlab-ctl, gitlab-backup restore, gitlab-psql, gitlab-rake, gitlab-rails runner). It proves the orchestration:
isolation flags, ordering, validations, failure handling and that every created object is removed. It does NOT prove that a real GitLab
restores correctly; that needs the end-to-end procedure in docs/APPLICATION_AWARE_BACKUP.md run against a disposable GitLab.
"""

from __future__ import annotations

import io
import os
import subprocess
import tarfile
import uuid
from pathlib import Path

import pytest

from backup_center.core.config import GitLabConfig, RestoreVerificationConfig, SSHConfig
from backup_center.providers.application.gitlab import restore_verify as rv

pytestmark = pytest.mark.skipif(os.environ.get("BC_DOCKER_TESTS") != "1", reason="set BC_DOCKER_TESTS=1 to run the Docker integration tests")
BASE = os.environ.get("BC_DOCKER_TEST_IMAGE", "redis:7-alpine")

DOCKERFILE = f"""FROM {BASE}
RUN adduser -D git && mkdir -p /var/opt/gitlab/backups /etc/gitlab /var/log/gitlab
COPY gitlab-ctl gitlab-backup gitlab-psql gitlab-rake gitlab-rails /usr/local/bin/
RUN chmod +x /usr/local/bin/*
"""
SCRIPTS = {
    "gitlab-ctl": "#!/bin/sh\nexit 0\n",
    "gitlab-backup": '#!/bin/sh\n[ "$1" = restore ] || exit 2\n[ "$GITLAB_ASSUME_YES" = 1 ] || { echo "would prompt"; exit 3; }\nn="${2#BACKUP=}"\nf=/var/opt/gitlab/backups/${n}_gitlab_backup.tar\n[ -f "$f" ] || { echo "no archive $f"; exit 1; }\ntar -tf "$f" >/dev/null || exit 1\necho "3|2|5|1" > /var/opt/gitlab/restored_counts\necho restored\n',
    "gitlab-psql": '#!/bin/sh\ncat /var/opt/gitlab/restored_counts 2>/dev/null || exit 1\n',
    "gitlab-rake": '#!/bin/sh\ncase "$1" in gitlab:doctor:secrets) [ -s /etc/gitlab/gitlab-secrets.json ] && echo "Failures: 0" || { echo "Failures: 4"; exit 1; };; esac\nexit 0\n',
    "gitlab-rails": '#!/bin/sh\nfor p in $(echo "$BC_PATHS" | tr "," " "); do echo "$p|true|true|7"; done\n',
}


class LocalSSH:
    should_cancel = None

    def __init__(self, tag: str):
        self.tag = tag

    def exec(self, argv, *, stdin=None, timeout=120, check=True, **kw):
        from backup_center.providers.proc import CommandError, run

        res = run(list(argv), input_data=stdin, timeout=timeout)
        if check and not res.ok:
            raise CommandError(f"failed (exit {res.returncode}): {res.tail()}", res)
        return res

    def exec_shell(self, script, *, stdin=None, timeout=120, check=True, **kw):
        from backup_center.providers.proc import CommandError, run

        res = run(["sh", "-c", script], input_data=stdin, timeout=timeout)
        if check and not res.ok:
            raise CommandError(f"failed (exit {res.returncode}): {res.tail()}", res)
        return res


def sh(*args: str) -> str:
    return subprocess.run(args, capture_output=True, text=True, check=False).stdout  # noqa: S603


@pytest.fixture(scope="module")
def image(tmp_path_factory):
    if subprocess.run(["docker", "image", "inspect", BASE], capture_output=True).returncode:  # noqa: S603, S607
        pytest.skip(f"base image {BASE} not present")
    d = tmp_path_factory.mktemp("img")
    (d / "Dockerfile").write_text(DOCKERFILE)
    for n, body in SCRIPTS.items():
        (d / n).write_text(body)
    tag = f"bc-test-fake-gitlab:{uuid.uuid4().hex[:8]}"
    r = subprocess.run(["docker", "build", "-q", "-t", tag, str(d)], capture_output=True, text=True)  # noqa: S603, S607
    if r.returncode:
        pytest.skip(f"cannot build the stand-in image: {r.stderr[-200:]}")
    yield tag
    subprocess.run(["docker", "rmi", "-f", tag], capture_output=True)  # noqa: S603, S607


def make_artifacts(tmp_path: Path, secrets: bool = True) -> Path:
    d = tmp_path / "gitlab"
    d.mkdir()
    with tarfile.open(d / "gitlab-backup.tar", "w") as t:
        data = b":gitlab_version: 17.5.2\n"
        ti = tarfile.TarInfo("backup_information.yml")
        ti.size = len(data)
        t.addfile(ti, io.BytesIO(data))
    with tarfile.open(d / "gitlab-config.tar", "w") as t:
        for n in (["gitlab.rb", "gitlab-secrets.json"] if secrets else ["gitlab.rb"]):
            data = b'{"secret_key_base":"abc"}' if n.endswith(".json") else b"external_url 'x'"
            ti = tarfile.TarInfo("./" + n)
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
    return d


SSHC = SSHConfig(host="prod.example.com", username="ali", private_key_path="/tmp/k", known_hosts_path="/tmp/kh")  # noqa: S108
HOSTC = SSHConfig(host="restore.example.com", username="ali", private_key_path="/tmp/k", known_hosts_path="/tmp/kh")  # noqa: S108
INV = {"before": {"counts": {"users": 3, "projects": 2, "issues": 5, "merge_requests": 1}, "sample_projects": ["group/app", "group/lib"]},
       "after": {"counts": {"users": 3, "projects": 2, "issues": 5, "merge_requests": 1}, "sample_projects": ["group/app", "group/lib"]}}


def leftovers() -> list[str]:
    names = sh("docker", "ps", "-a", "--filter", "name=bc-restore-", "--format", "{{.Names}}").split()
    vols = sh("docker", "volume", "ls", "--filter", "name=bc-restore-", "--format", "{{.Name}}").split()
    return names + vols


@pytest.fixture()
def harness(image, tmp_path, monkeypatch):
    work = tmp_path / "work"
    cfg = GitLabConfig(container="gitlab")
    r = RestoreVerificationConfig(host_source="restore-host", work_dir=f"{work}", image=image, pull_image=False, memory="256m", startup_timeout_seconds=60, restore_timeout_seconds=120, sample_projects=2)
    ids = {"prod": "ENGINE-PROD", "host": "ENGINE-RESTORE"}
    monkeypatch.setattr(rv, "engine_id", lambda ssh: ids[ssh.tag])

    def push(ssh_cfg, local_dir, names, remote_dir, **kw):
        os.makedirs(remote_dir, exist_ok=True)
        for n in names:
            subprocess.run(["cp", str(Path(local_dir) / n), str(Path(remote_dir) / n)], check=True)  # noqa: S603, S607

    monkeypatch.setattr(rv.rsync, "push_files", push)
    logs: list[tuple[str, str]] = []

    def go(artifacts: Path, inventory=INV, **over):
        return rv.run_restore_verification(
            job_id="aabbccddeeff00112233", app=cfg, rv=r, prod_ssh_cfg=SSHC, prod=LocalSSH("prod"), host_cfg=HOSTC, host=LocalSSH("host"),  # type: ignore[arg-type]
            snapshot_application={"edition": "CE", "version": "17.5.2"}, backup_name="bcabcdef012345", artifacts_dir=artifacts, inventory=inventory,
            log=lambda lvl, m: logs.append((lvl, m)), sleep=lambda s: None, **over,
        )  # fmt: skip

    return go, logs, ids


def test_successful_isolated_restore_validates_and_cleans_up(harness, tmp_path):
    go, logs, _ = harness
    assert leftovers() == []
    report = go(make_artifacts(tmp_path))
    assert report["passed"] and report["restored_counts"] == {"users": 3, "projects": 2, "issues": 5, "merge_requests": 1}
    v = {x["name"]: x for x in report["validations"]}
    assert v["gitlab-backup restore"]["ok"] and v["secrets decrypt (gitlab:doctor:secrets)"]["ok"] and v["project group/app"]["ok"] and v["restored users"]["ok"]
    assert [s["step"] for s in report["steps"]][0].startswith("isolation checks") and report["duration_s"] > 0
    assert leftovers() == []  # container, volumes (and the work directory) are gone
    assert not (tmp_path / "work" / "bc-restore-aabbccddeeff").exists()
    # secrets never appear in the log or the report
    assert "secret_key_base" not in repr(logs) + repr(report) and "abc" not in repr(report["restore_output_tail"])


def test_restore_runs_isolated_without_network(harness, tmp_path, monkeypatch):
    """The container must be created with --network none, a memory limit and no published ports."""
    go, _, _ = harness
    seen: list[list[str]] = []
    real = LocalSSH.exec

    def spy(self, argv, **kw):
        seen.append(list(argv))
        return real(self, argv, **kw)

    monkeypatch.setattr(LocalSSH, "exec", spy)
    go(make_artifacts(tmp_path))
    run_cmds = [a for a in seen if a[:3] == ["docker", "run", "-d"]]
    assert len(run_cmds) == 1
    c = run_cmds[0]
    assert c[c.index("--network") + 1] == "none" and "--memory" in c and "-p" not in c and "--publish" not in c and "--privileged" not in c
    assert all("--network" in a and a[a.index("--network") + 1] == "none" for a in seen if a[:3] == ["docker", "run", "--rm"])
    assert any("GITLAB_OMNIBUS_CONFIG" in x and "smtp_enable']=false" in x for x in c)
    removals = [a for a in seen if a[:2] in (["docker", "rm"], ["docker", "volume"]) and "rm" in a[:3]]
    assert removals and all(a[-1].startswith("bc-restore-") for a in removals)  # only objects this verification created

def test_refuses_to_restore_into_the_production_engine(harness, tmp_path):
    go, _, ids = harness
    ids["host"] = ids["prod"]
    with pytest.raises(rv.RestoreFailed) as e:
        go(make_artifacts(tmp_path))
    assert "shares its Docker engine with production" in str(e.value) and leftovers() == []


def test_refuses_the_production_host_itself(image, tmp_path):
    with pytest.raises(ValueError):
        rv.assert_isolated(SSHC, LocalSSH("prod"), SSHC, LocalSSH("host"))  # type: ignore[arg-type]


def test_missing_secrets_fail_before_anything_is_started(harness, tmp_path):
    go, _, _ = harness
    with pytest.raises(rv.RestoreFailed) as e:
        go(make_artifacts(tmp_path, secrets=False))
    assert "gitlab-secrets.json" in str(e.value) and leftovers() == []


def test_restored_data_that_does_not_match_production_fails(harness, tmp_path):
    go, _, _ = harness
    bad = {"before": {"counts": {"users": 3, "projects": 40, "issues": 5, "merge_requests": 1}}, "after": {"counts": {"users": 3, "projects": 42, "issues": 5, "merge_requests": 1}}}
    with pytest.raises(rv.RestoreFailed) as e:
        go(make_artifacts(tmp_path), inventory=bad)
    assert "restored projects" in str(e.value) and e.value.report["passed"] is False and leftovers() == []


def test_without_inventory_the_gap_is_reported_not_hidden(harness, tmp_path):
    go, _, _ = harness
    report = go(make_artifacts(tmp_path), inventory={})
    v = {x["name"]: x for x in report["validations"]}
    assert report["passed"] and v["restored data amount"]["performed"] is False and v["sample projects"]["performed"] is False


def test_failed_restore_command_is_reported_and_cleaned_up(harness, tmp_path):
    go, _, _ = harness
    d = make_artifacts(tmp_path)
    (d / "gitlab-backup.tar").write_bytes(b"this is not a tar archive" * 100)  # the restore itself fails
    with pytest.raises(rv.RestoreFailed) as e:
        go(d)
    assert "restore failed" in str(e.value) and e.value.report["passed"] is False and leftovers() == []
    assert [v["name"] for v in e.value.report["validations"]] == ["restore host disk space", "gitlab-backup restore"]


def test_cleanup_refuses_unexpected_names(tmp_path):
    logs: list[tuple[str, str]] = []

    class Boom:
        def exec(self, *a, **k):
            raise AssertionError("must not run")

        exec_shell = exec

    rv.cleanup(Boom(), "production-gitlab", "/var/lib/x/y", lambda lvl, m: logs.append((lvl, m)))  # type: ignore[arg-type]
    assert logs and "refusing" in logs[0][1]

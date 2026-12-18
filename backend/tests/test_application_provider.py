"""Application-aware backup: configuration, command construction, remote execution (real shell, local), archive verification."""

from __future__ import annotations

import io
import tarfile
import time
from pathlib import Path

import pytest
from pydantic import ValidationError

from backup_center.core.config import GitLabConfig, SourceConfig
from backup_center.providers.application.gitlab import config_scan, remote, verify
from backup_center.providers.proc import CommandError, run

SSH = {"host": "gl.example.com", "username": "ali", "private_key_path": "/tmp/k", "known_hosts_path": "/tmp/kh"}  # noqa: S108


def gitlab_source(**app) -> dict:
    return {"id": "gitlab", "name": "GitLab", "ssh": SSH, "application": {"type": "gitlab", "deployment": "docker", "container": "gitlab", **app}}


# ---------------------------------------------------------------------------------------------- configuration
def test_gitlab_source_validates_and_is_exclusive():
    cfg = SourceConfig.model_validate(gitlab_source())
    assert cfg.application and cfg.application.container == "gitlab" and cfg.application.backup_path == "/var/opt/gitlab/backups"
    with pytest.raises(ValidationError):
        SourceConfig.model_validate({**gitlab_source(), "directories": [{"name": "d", "remote_path": "/srv/d/"}]})  # application sources are standalone


def test_existing_source_types_unchanged():
    cfg = SourceConfig.model_validate({"id": "a", "name": "A", "ssh": SSH, "directories": [{"name": "d", "remote_path": "/srv/d/"}]})
    assert cfg.application is None
    with pytest.raises(ValidationError):
        SourceConfig.model_validate({"id": "a", "name": "A", "ssh": SSH})  # still needs something to back up


@pytest.mark.parametrize("bad", [
    {"deployment": "docker", "container": None},
    {"deployment": "docker-compose", "compose_file": "/srv/gl/docker-compose.yml"},  # service missing
    {"container": "gl; rm -rf /"},
    {"container": "gitlab", "backup_path": "relative/path"},
    {"container": "gitlab", "backup_path": "/var/../etc"},
    {"container": "gitlab", "skip": ["db", "nope"]},
    {"container": "gitlab", "skip": ["db", "db"]},
    {"container": "gitlab", "extra_files": ["rel/.env"]},
])
def test_gitlab_config_rejects_unsafe_values(bad):
    base = {"deployment": "docker", "container": "gitlab"}
    with pytest.raises(ValidationError):
        GitLabConfig.model_validate({**base, **bad})


def test_compose_config_ok():
    c = GitLabConfig.model_validate({"deployment": "docker-compose", "compose_file": "/opt/gitlab/docker-compose.yml", "compose_service": "gitlab", "skip": ["registry"]})
    assert c.compose_service == "gitlab"


# ---------------------------------------------------------------------------------------------- command construction
def test_generation_argv_docker_and_compose():
    d = GitLabConfig.model_validate({"deployment": "docker", "container": "gitlab", "strategy": "copy", "skip": ["registry", "pages"]})
    name = remote.backup_name("12345678-1234-1234-1234-123456789abc")
    assert name == "bc123456781234"
    assert remote.generation_argv(remote.Target(d), name) == ["docker", "exec", "gitlab", "gitlab-backup", "create", f"BACKUP={name}", "CRON=1", "STRATEGY=copy", "SKIP=registry,pages"]
    c = GitLabConfig.model_validate({"deployment": "docker-compose", "compose_file": "/opt/gitlab/docker-compose.yml", "compose_service": "gitlab", "compose_project": "gl", "compose_project_directory": "/opt/gitlab"})
    assert remote.generation_argv(remote.Target(c), name) == [
        "docker", "compose", "-p", "gl", "--project-directory", "/opt/gitlab", "-f", "/opt/gitlab/docker-compose.yml", "exec", "-T", "gitlab",
        "gitlab-backup", "create", f"BACKUP={name}", "CRON=1",
    ]
    with pytest.raises(ValueError):
        remote.generation_argv(remote.Target(d), "x; reboot")


def test_remote_dir_removal_is_restricted():
    class Boom:
        def exec_shell(self, *a, **k):
            raise AssertionError("must not run")

    with pytest.raises(ValueError):
        remote.remove_exec_dir(Boom(), "/")  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        remote.remove_exec_dir(Boom(), "/var/tmp/bc-../../etc")  # type: ignore[arg-type]


# ---------------------------------------------------------------------------------------------- configuration scan
GITLAB_RB = """
external_url 'https://git.example.com'
registry_external_url 'https://registry.example.com'
# postgresql['enable'] = false
gitlab_rails['db_host'] = 'pg.internal'
gitlab_rails['db_password'] = 'hunter2-must-not-leak'
redis['enable'] = false
gitlab_rails['redis_host'] = 'redis.internal'
gitlab_rails['object_store']['enabled'] = true
gitlab_rails['backup_path'] = '/mnt/backups'
registry['storage'] = { 's3' => { 'bucket' => 'b' } }
"""


def test_config_scan_finds_dependencies_without_leaking_secrets():
    s = config_scan.parse_settings(GITLAB_RB)
    assert s["gitlab_rails['backup_path']"] == "/mnt/backups"
    assert "hunter2" not in repr(s)
    deps = {d["id"]: d for d in config_scan.external_dependencies(s, [], ["gitlab-runner"])}
    assert set(deps) >= {"external-postgresql", "external-redis", "object-storage", "registry-storage", "runner-gitlab-runner"}
    assert deps["external-redis"]["coverage"] == "not_covered" and deps["object-storage"]["coverage"] == "not_covered"
    assert deps["registry-storage"]["coverage"] == "not_covered"  # s3-backed registry is not in the native archive
    assert deps["external-postgresql"]["coverage"] == "native"  # dumped through the configured connection...
    assert "server itself" in deps["external-postgresql"]["note"]  # ...but the server is not covered


def test_config_scan_default_install_has_no_dependencies():
    assert config_scan.external_dependencies(config_scan.parse_settings("external_url 'https://g.example.com'\n"), [], []) == []


def test_commented_settings_are_ignored():
    assert "postgresql['enable']" not in config_scan.parse_settings("# postgresql['enable'] = false\n")


# ---------------------------------------------------------------------------------------------- archive verification
def _tar(path: Path, members: dict[str, bytes], extra_names: list[str] | None = None) -> Path:
    with tarfile.open(path, "w") as t:
        for name, data in {**members, **{n: b"x" for n in (extra_names or [])}}.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
    return path


INFO = b":gitlab_version: 17.5.2\n:backup_created_at: 2026-12-18 03:00:00 UTC\n:skipped: pages\n"


def good_members() -> dict[str, bytes]:
    return {"backup_information.yml": INFO, "db/database.sql.gz": b"z", "repositories/p.bundle": b"r", "uploads.tar.gz": b"u", "builds.tar.gz": b"b", "artifacts.tar.gz": b"a",
            "lfs.tar.gz": b"l", "terraform_state.tar.gz": b"t", "registry.tar.gz": b"g", "packages.tar.gz": b"p", "ci_secure_files.tar.gz": b"c", "external_diffs.tar.gz": b"e"}


def test_verify_good_archive(tmp_path):
    rep = verify.verify_application_archive(_tar(tmp_path / "a.tar", good_members()), [], "17.5.2-ee")
    assert rep.structure_ok and not rep.failures
    assert rep.facts["backup_information"]["gitlab_version"] == "17.5.2"
    assert rep.facts["backup_information"]["skipped"] == ["pages"]


def test_verify_missing_database_is_fatal(tmp_path):
    m = good_members()
    del m["db/database.sql.gz"]
    rep = verify.verify_application_archive(_tar(tmp_path / "a.tar", m), [], None)
    assert not rep.structure_ok and any("db" in f for f in rep.failures)
    # when the operator skipped it on purpose it is fine
    assert verify.verify_application_archive(tmp_path / "a.tar", ["db"], None).structure_ok


def test_verify_missing_information_file(tmp_path):
    m = good_members()
    del m["backup_information.yml"]
    rep = verify.verify_application_archive(_tar(tmp_path / "a.tar", m), [], None)
    assert not rep.structure_ok and "backup_information.yml" in rep.failures[0]


def test_verify_truncated_archive(tmp_path):
    p = _tar(tmp_path / "a.tar", {**good_members(), "big.bin": b"0" * 300000})
    p.write_bytes(p.read_bytes()[: p.stat().st_size // 2])
    rep = verify.verify_application_archive(p, [], None)
    assert not rep.structure_ok and "tar" in rep.failures[0].lower()


def test_verify_rejects_path_traversal_members(tmp_path):
    p = _tar(tmp_path / "a.tar", good_members(), ["../../etc/cron.d/evil"])
    rep = verify.verify_application_archive(p, [], None)
    assert not rep.structure_ok and any("unsafe" in f for f in rep.failures)


def test_verify_flags_version_mismatch(tmp_path):
    rep = verify.verify_application_archive(_tar(tmp_path / "a.tar", good_members()), [], "17.6.0")
    assert rep.facts.get("version_mismatch") is True


def test_config_archive_coverage_names_only(tmp_path):
    full = _tar(tmp_path / "c.tar", {"./gitlab.rb": b"external_url 'x'", "./gitlab-secrets.json": b"{}", "./ssl/a.crt": b"c", "./trusted-certs/ca.crt": b"c", "./ssh_host_ed25519_key": b"k"})
    rep, cov = verify.verify_config_archive(full)
    assert rep.structure_ok and all(cov.values())
    rep, cov = verify.verify_config_archive(_tar(tmp_path / "c2.tar", {"./gitlab.rb": b"x"}))
    assert cov["gitlab.rb"] and not cov["gitlab-secrets.json"]


# ---------------------------------------------------------------------------------------------- detached remote execution (real shell)
class LocalSSH:
    """Runs the remote scripts in a local shell: the same quoting, flock and pid/exit protocol as on a real host."""

    def exec_shell(self, script, *, stdin=None, timeout=120, check=True, on_line=None, capture_stdout=True):
        res = run(["sh", "-c", script], input_data=stdin, timeout=timeout)
        if check and not res.ok:
            raise CommandError(f"failed (exit {res.returncode}): {res.tail()}", res)
        return res

    def exec(self, argv, **kw):
        import shlex

        return self.exec_shell(" ".join(shlex.quote(a) for a in argv), **kw)


def wait_for(ssh, d, name, state, seconds=15):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        st = remote.probe(ssh, d, name)
        if st["state"] == state:
            return st
        time.sleep(0.2)
    raise AssertionError(f"never reached {state}: {st}")


def test_detached_generation_lifecycle(tmp_path):
    ssh = LocalSSH()
    d = tmp_path / "bc-12345678-1234-1234-1234-123456789abc"
    d.mkdir()
    lock = str(tmp_path / "l.lock")
    name = "bcdeadbeef0001"
    argv = ["sh", "-c", f"echo working {name}; sleep 2; echo done"]  # the name appears in the process arguments, like BACKUP=<name>
    assert remote.probe(ssh, str(d), name) == {"state": "nostart"}
    assert remote.launch_generation(ssh, argv, str(d), lock) == "started"
    assert wait_for(ssh, str(d), name, "running")["state"] == "running"
    # a second generation for the same source is refused by the remote lock while the first one runs
    d2 = tmp_path / "bc-22345678-1234-1234-1234-123456789abc"
    d2.mkdir()
    assert remote.launch_generation(ssh, argv, str(d2), lock) == "locked"
    st = wait_for(ssh, str(d), name, "finished")
    assert st["exit_code"] == 0
    assert "done" in remote.tail_log(ssh, str(d))
    # the lock is free again once the process ended (no stale lock to clean up)
    d3 = tmp_path / "bc-32345678-1234-1234-1234-123456789abc"
    d3.mkdir()
    assert remote.launch_generation(ssh, ["sh", "-c", "exit 0"], str(d3), lock) == "started"


def test_failed_generation_reports_exit_code(tmp_path):
    ssh = LocalSSH()
    d = tmp_path / "g"
    d.mkdir()
    remote.launch_generation(ssh, ["sh", "-c", "echo boom >&2; exit 3"], str(d), str(tmp_path / "l.lock"))
    st = wait_for(ssh, str(d), "x", "finished")
    assert st["exit_code"] == 3 and "boom" in remote.tail_log(ssh, str(d))


def test_dead_process_without_exit_file_is_not_confused_with_running(tmp_path):
    ssh = LocalSSH()
    d = tmp_path / "g"
    d.mkdir()
    (d / "pid").write_text("999999\n")  # no such process, no exit file: crashed host / killed wrapper
    assert remote.probe(ssh, str(d), "x") == {"state": "dead"}


def test_pid_reuse_by_unrelated_process_is_not_running(tmp_path):
    import os

    ssh = LocalSSH()
    d = tmp_path / "g"
    d.mkdir()
    (d / "pid").write_text(f"{os.getpid()}\n")  # alive, but its command line does not mention our backup name
    assert remote.probe(ssh, str(d), "bcneverseen00001") == {"state": "dead"}


def test_backup_upload_connection_is_detected_but_never_kept():
    s = config_scan.parse_settings("gitlab_rails['backup_upload_connection'] = { 'provider' => 'AWS', 'aws_access_key_id' => 'AKIAEXAMPLEKEY', 'aws_secret_access_key' => 'xyz' }\n")
    assert s["gitlab_rails['backup_upload_connection']"] == "<redacted>" and "AKIA" not in repr(s)
    assert "backup-upload" in {d["id"] for d in config_scan.external_dependencies(s, [], [])}

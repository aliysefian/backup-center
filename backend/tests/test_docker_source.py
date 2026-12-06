from __future__ import annotations

import json

import pytest
from conftest import SRC_YAML
from pydantic import ValidationError

from backup_center.core.config import SourceConfig
from backup_center.providers.docker.remote import ContainerInfo, RemoteDocker, bind_mounts, volume_mounts
from backup_center.providers.proc import CmdResult, CommandError

SSH = SRC_YAML["ssh"]


def _src(docker: dict, **extra) -> dict:
    return {"id": "d1", "name": "Docker", "ssh": SSH, "docker": docker, **extra}


def test_docker_only_source_is_valid():
    cfg = SourceConfig.model_validate(_src({"containers": ["web"]}))
    assert cfg.docker and cfg.docker.include_volumes and cfg.docker.consistency == "none"


@pytest.mark.parametrize(
    "docker",
    [
        {},  # nothing selected
        {"containers": ["web;rm -rf /"]},
        {"containers": ["web"], "helper_image": "alpine; id"},
        {"volumes": ["data"], "consistency": "stop"},  # stop needs containers
        {"volumes": ["data"], "compose_files": ["relative/compose.yml"]},
    ],
)
def test_invalid_docker_config_rejected(docker):
    with pytest.raises(ValidationError):
        SourceConfig.model_validate(_src(docker))


def test_docker_directory_name_reserved():
    with pytest.raises(ValidationError):
        SourceConfig.model_validate({**SRC_YAML, "directories": [{"name": "docker", "remote_path": "/srv/x"}]})


def _info(mounts: list[dict]) -> ContainerInfo:
    return ContainerInfo("web", True, False, mounts, {})


def test_bind_mount_discovery_skips_runtime_and_excluded_paths():
    info = _info([
        {"Type": "bind", "Source": "/srv/app/data", "Destination": "/data", "RW": True},
        {"Type": "bind", "Source": "/var/run/docker.sock", "Destination": "/sock"},
        {"Type": "bind", "Source": "/srv/app/secrets", "Destination": "/s"},
        {"Type": "volume", "Name": "pgdata", "Source": "/var/lib/docker/volumes/pgdata/_data"},
    ])
    found = bind_mounts(info, ["/srv/app/secrets"])
    assert [m["source"] for m in found] == ["/srv/app/data"]
    assert volume_mounts(info) == ["pgdata"]


class FakeSSH:
    def __init__(self, stdout: str = "", ok: bool = True):
        self.calls: list[str] = []
        self.stdout, self.ok = stdout, ok

    def _res(self) -> CmdResult:
        return CmdResult(argv=[], returncode=0 if self.ok else 1, stdout=self.stdout, stderr="", duration=0)

    def exec(self, argv, **kw):
        self.calls.append(" ".join(argv))
        return self._res()

    def exec_shell(self, script, **kw):
        self.calls.append(script)
        return self._res()


def _rd(ssh: FakeSSH) -> RemoteDocker:
    return RemoteDocker(ssh, SourceConfig.model_validate(_src({"volumes": ["data"]})).docker)  # type: ignore[arg-type]


def test_tar_volume_is_read_only_offline_and_never_pulls():
    ssh = FakeSSH()
    _rd(ssh).tar_volume("data", "/tmp/bc-x/volume-data.tar")
    script = ssh.calls[0]
    assert "--pull never" in script and "--network none" in script and "data:/v:ro" in script
    assert script.endswith("> /tmp/bc-x/volume-data.tar")


def test_inspect_parses_state_and_mounts():
    raw = [{"State": {"Running": True, "Paused": False}, "Mounts": [{"Type": "volume", "Name": "v"}]}]
    info = _rd(FakeSSH(json.dumps(raw))).inspect("web")
    assert info.running and not info.paused and volume_mounts(info) == ["v"]


def test_inspect_rejects_garbage():
    with pytest.raises(CommandError):
        _rd(FakeSSH("not json")).inspect("web")


def test_containers_always_resumed_even_when_resume_partially_fails():
    from backup_center.backup.pipeline import Run, _release_containers

    class Ctx:
        def __init__(self):
            self.logs, self.warnings = [], []

        def log(self, lvl, msg):
            self.logs.append((lvl, msg))

        def warn(self, msg):
            self.warnings.append(msg)

    class Docker:
        def __init__(self):
            self.done = []

        def control(self, action, name):
            if name == "a":
                raise CommandError("boom")
            self.done.append((action, name))

    run = Run(ctx=Ctx(), ssh=None, job_dir=None, mirror_root=None, remote_dir="", password=None)  # type: ignore[arg-type]
    run.docker = Docker()  # type: ignore[assignment]
    run.docker_paused, run.docker_stopped = ["a", "b"], ["c"]
    _release_containers(run)
    assert run.docker.done == [("unpause", "b"), ("start", "c")]  # type: ignore[attr-defined]
    assert run.ctx.warnings and not run.docker_paused and not run.docker_stopped
    _release_containers(run)  # idempotent
    assert len(run.docker.done) == 2  # type: ignore[attr-defined]

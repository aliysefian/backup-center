"""Docker operations on the production host over SSH: inspect, volume archives, container pause/stop.

Every command is an argv (quoted by SSHClient); nothing is pulled and no container is created except a
throwaway helper that mounts one volume read-only without network access.
"""

from __future__ import annotations

import json
import shlex
from dataclasses import dataclass
from typing import Any

from ...core.config import DockerConfig
from ..proc import CommandError
from ..ssh.client import SSHClient

# bind sources that are never data (runtime sockets, kernel filesystems)
_SKIP_BIND_PREFIXES = ("/proc", "/sys", "/dev", "/run", "/var/run")


@dataclass
class ContainerInfo:
    name: str
    running: bool
    paused: bool
    mounts: list[dict[str, Any]]
    raw: dict[str, Any]


class RemoteDocker:
    def __init__(self, ssh: SSHClient, cfg: DockerConfig):
        self.ssh = ssh
        self.cfg = cfg

    def version(self) -> str:
        return self.ssh.exec(["docker", "version", "--format", "{{.Server.Version}}"], timeout=60).stdout.strip()

    def inspect(self, container: str) -> ContainerInfo:
        res = self.ssh.exec(["docker", "inspect", "--type", "container", container], timeout=60)
        try:
            raw = json.loads(res.stdout)[0]
        except (ValueError, IndexError, KeyError) as e:
            raise CommandError(f"unexpected docker inspect output for {container}") from e
        state = raw.get("State") or {}
        return ContainerInfo(container, bool(state.get("Running")), bool(state.get("Paused")), list(raw.get("Mounts") or []), raw)

    def volume_exists(self, name: str) -> bool:
        return self.ssh.exec(["docker", "volume", "inspect", name], check=False, timeout=60).ok

    def image_exists(self, image: str) -> bool:
        return self.ssh.exec(["docker", "image", "inspect", image], check=False, timeout=60).ok

    def tar_volume(self, name: str, remote_file: str) -> None:
        argv = [
            "docker", "run", "--rm", "--pull", "never", "--network", "none", "-v", f"{name}:/v:ro",
            self.cfg.helper_image, "tar", "-C", "/v", "-cf", "-", ".",
        ]  # fmt: skip
        self.ssh.exec_shell(
            f"umask 077; {' '.join(shlex.quote(a) for a in argv)} > {shlex.quote(remote_file)}",
            timeout=self.cfg.volume_timeout_seconds,
        )

    def save_inspect(self, containers: list[str], remote_file: str) -> None:
        argv = ["docker", "inspect", "--type", "container", *containers]
        self.ssh.exec_shell(f"umask 077; {' '.join(shlex.quote(a) for a in argv)} > {shlex.quote(remote_file)}", timeout=120)

    def tar_files(self, paths: list[str], remote_file: str) -> None:
        rel = [p.lstrip("/") for p in paths]
        self.ssh.exec_shell(
            f"umask 077; tar -C / -cf {shlex.quote(remote_file)} -- {' '.join(shlex.quote(r) for r in rel)}", timeout=300,
        )  # fmt: skip

    def control(self, action: str, container: str) -> None:
        assert action in {"pause", "unpause", "stop", "start"}
        self.ssh.exec(["docker", action, container], timeout=300)


def bind_mounts(info: ContainerInfo, exclude: list[str]) -> list[dict[str, Any]]:
    """Host directories bind-mounted into a container that are worth backing up."""
    out = []
    for m in info.mounts:
        if m.get("Type") != "bind":
            continue
        src = str(m.get("Source") or "").rstrip("/")
        if not src.startswith("/") or ".." in src.split("/") or "\n" in src:
            continue
        if any(src == p or src.startswith(p + "/") for p in _SKIP_BIND_PREFIXES):
            continue
        if any(src == e.rstrip("/") or src.startswith(e.rstrip("/") + "/") for e in exclude):
            continue
        out.append({"source": src, "destination": m.get("Destination"), "rw": bool(m.get("RW", True))})
    return out


def volume_mounts(info: ContainerInfo) -> list[str]:
    return [str(m["Name"]) for m in info.mounts if m.get("Type") == "volume" and m.get("Name")]

"""Local Docker access of the producer. Containers are located by Compose labels (the compose file is never parsed) or by name; every argv is a list."""

from __future__ import annotations

import os
from pathlib import Path

from .config import Container
from .util import ExportError, run

DOCKER = os.environ.get("BACKUP_EXPORT_DOCKER", "docker")  # a test hook; the service environment is root-controlled


def resolve(c: Container, *, timeout: float = 60) -> str:
    if c.deployment == "docker":
        assert c.container
        rc, out, err = run([DOCKER, "inspect", "-f", "{{.State.Running}}", "--", c.container], timeout=timeout)
        if rc != 0 or out.strip() != b"true":
            raise ExportError("container_not_running", f"container {c.container} is not running")
        return c.container
    rc, out, err = run([DOCKER, "ps", "-q", "--no-trunc", "--filter", f"label=com.docker.compose.project={c.project}", "--filter", f"label=com.docker.compose.service={c.service}"], timeout=timeout)
    ids = out.decode().split()
    if rc != 0:
        raise ExportError("docker_unavailable", "docker ps failed: " + err[-200:])
    if not ids:
        raise ExportError("container_not_running", f"no running container for {c.project}/{c.service}")
    if len(ids) > 1:
        raise ExportError("ambiguous_container", f"{c.project}/{c.service} runs {len(ids)} replicas: configure the container name of the one that holds the data")
    return ids[0]


def exec_argv(container: str, argv: list[str], *, env_names: tuple[str, ...] = (), interactive: bool = False) -> list[str]:
    """`docker exec`; env_names are passed by NAME only (the value comes from the producer's environment, never from argv)."""
    out = [DOCKER, "exec"]
    if interactive:
        out.append("-i")
    for n in env_names:
        out += ["-e", n]
    return [*out, "--", container, *argv]


def exec_run(container: str, argv: list[str], *, env: dict[str, str] | None = None, stdout_path: Path | None = None, stdin_path: Path | None = None, timeout: float = 3600,
             deadline: float | None = None, secrets_: tuple[str, ...] = ()) -> tuple[int, bytes, str]:  # fmt: skip
    names = tuple((env or {}).keys())
    return run(exec_argv(container, argv, env_names=names, interactive=stdin_path is not None), env=env, stdout_path=stdout_path, stdin_path=stdin_path, timeout=timeout, deadline=deadline, secrets_=secrets_)

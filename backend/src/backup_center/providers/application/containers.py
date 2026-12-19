"""How to run a command inside an application's container on the production host (plain Docker or Docker Compose)."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ...core.config import ContainerApplication
from ..proc import CommandError
from ..ssh.client import SSHClient

_ID = re.compile(r"[0-9a-f]{12,64}")


@dataclass
class ContainerRef:
    cfg: ContainerApplication

    def compose_prefix(self) -> list[str]:
        c = self.cfg
        argv = ["docker", "compose"]
        if c.compose_project:
            argv += ["-p", c.compose_project]
        if c.compose_project_directory:
            argv += ["--project-directory", c.compose_project_directory]
        assert c.compose_file and c.compose_service
        return [*argv, "-f", c.compose_file]

    def resolve(self, ssh: SSHClient) -> str:
        """Container name (docker) or id (compose) used for every later `docker exec/inspect/top`. A scaled compose service is ambiguous
        and rejected: name the container explicitly instead of guessing which replica holds the database."""
        c = self.cfg
        if c.deployment == "docker":
            assert c.container
            return c.container
        assert c.compose_service
        out: list[str] = []
        if c.compose_project:
            # Docker's own compose labels identify the container without parsing the compose file, which fails when the project is split
            # across several files (a service without an image or build in the first file is "an invalid compose project").
            out = ssh.exec(["docker", "ps", "-q", "--no-trunc", "--filter", f"label=com.docker.compose.project={c.compose_project}",
                            "--filter", f"label=com.docker.compose.service={c.compose_service}"], timeout=60, check=False).stdout.split()  # fmt: skip
        if not out:
            out = ssh.exec([*self.compose_prefix(), "ps", "-q", c.compose_service], timeout=60).stdout.split()
        ids = [x for x in out if _ID.fullmatch(x)]
        if not ids:
            raise CommandError(f"compose service {c.compose_service!r} has no running container")
        if len(ids) > 1:
            raise CommandError(f"compose service {c.compose_service!r} runs {len(ids)} replicas: configure the container name of the one that holds the data")
        return ids[0]

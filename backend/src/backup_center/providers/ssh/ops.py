"""Fixed, parameterised remote operations (no free-form command execution)."""

from __future__ import annotations

import re
import shlex

from ...core.logging import redact
from ..proc import CommandError
from .client import SSHClient

_JOB_DIR = re.compile(r"^/[A-Za-z0-9_./-]+/bc-[0-9a-f-]{36}$")


def remote_job_dir(tmp_dir: str, job_id: str) -> str:
    return f"{tmp_dir.rstrip('/')}/bc-{job_id}"


def make_remote_dir(ssh: SSHClient, path: str) -> None:
    ssh.exec_shell(f"rm -rf -- {shlex.quote(path)} && mkdir -p -m 700 -- {shlex.quote(path)}", timeout=60)


def remove_remote_dir(ssh: SSHClient, path: str) -> None:
    """Delete only directories created by this application (name pattern enforced)."""
    if not _JOB_DIR.match(path):
        raise ValueError(f"refusing to delete unexpected remote path {path!r}")
    ssh.exec_shell(f"rm -rf -- {shlex.quote(path)}", timeout=120, check=False)


def remote_sha256(ssh: SSHClient, base_dir: str, names: list[str], *, timeout: float = 24 * 3600) -> dict[str, str]:
    """SHA-256 of exact files below base_dir (NUL-separated list on stdin; nice'd; read-only)."""
    from ...verification.checksums import parse_sha256sum_output

    if not names:
        return {}
    script = (
        f"cd -- {shlex.quote(base_dir)} && "
        # no word-splitting of a variable: zsh (unlike sh/bash) does not split unquoted $P
        "if command -v ionice >/dev/null 2>&1; then nice -n 10 ionice -c2 -n7 xargs -0 -r sha256sum --; "
        "else nice -n 10 xargs -0 -r sha256sum --; fi"
    )
    res = ssh.exec_shell(script, stdin="\0".join(names) + "\0", timeout=timeout, check=False)
    if res.returncode not in (0, 123):  # xargs 123: some sha256sum invocations failed (e.g. vanished file)
        raise CommandError(f"remote sha256sum failed (exit {res.returncode}): {redact(res.tail())}", res, transient=res.returncode == 255)
    return parse_sha256sum_output(res.stdout)


def remote_sizes(ssh: SSHClient, base_dir: str, names: list[str]) -> dict[str, int]:
    script = f"cd -- {shlex.quote(base_dir)} && xargs -0 -r stat -c '%s %n' --"
    res = ssh.exec_shell(script, stdin="\0".join(names) + "\0", timeout=300)
    out = {}
    for line in res.stdout.splitlines():
        size, _, name = line.partition(" ")
        out[name] = int(size)
    return out

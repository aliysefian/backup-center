"""Remote PostgreSQL logical backup via native tools (pg_dump / pg_dumpall), run on the production host.

Three adapters share one interface: host (tools on the production host), docker (docker exec into the
database container on that host) and tunnel (pg_dump runs locally through an SSH port forward).
"""

from __future__ import annotations

import contextlib
import re
import shlex
import socket
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path

from ...core.config import PostgresConfig, SSHConfig
from ..proc import CommandError, run
from ..ssh.client import SSHClient, require_command_channel, ssh_base_opts

_NICE_WRAP = (
    'if command -v ionice >/dev/null 2>&1; then exec nice -n {nice} ionice -c2 -n7 "$@"; '
    'else exec nice -n {nice} "$@"; fi'
)


class RemotePostgres:
    def __init__(self, ssh: SSHClient, cfg: PostgresConfig, password: str | None, should_cancel: Callable[[], bool] | None = None):
        self.ssh = ssh
        self.cfg = cfg
        self.password = password or ""
        self.should_cancel = should_cancel

    # ---- command construction ------------------------------------------------------------------
    def _conn_args(self) -> list[str]:
        return ["--host", self.cfg.host, "--port", str(self.cfg.port), "--username", self.cfg.username]

    def _tool(self, tool: str, args: list[str]) -> list[str]:
        if self.cfg.mode == "docker":
            return ["docker", "exec", "-i", "-e", "PGPASSWORD", self.cfg.docker_container or "", tool, *args]
        return [tool, *args]

    def _script(self, argv: list[str], *, redirect_to: str | None = None, nice: bool = True) -> str:
        """Script for the remote shell. Password arrives on stdin (never in argv or on disk)."""
        q = " ".join(shlex.quote(a) for a in argv)
        wrap = _NICE_WRAP.format(nice=self.cfg.nice) if nice else 'exec "$@"'
        redir = f" > {shlex.quote(redirect_to)}" if redirect_to else ""
        return (
            "umask 077; IFS= read -r PGPASSWORD; export PGPASSWORD; "
            '[ -n "$PGPASSWORD" ] || unset PGPASSWORD; '
            f"set -- {q}; {{ {wrap}; }}{redir}"
        )

    def _run(self, argv: list[str], *, redirect_to: str | None = None, timeout: float = 3600, nice: bool = True):  # noqa: ANN202
        return self.ssh.exec_shell(
            self._script(argv, redirect_to=redirect_to, nice=nice),
            stdin=self.password + "\n", timeout=timeout,
        )  # fmt: skip

    # ---- public API ----------------------------------------------------------------------------
    def server_version(self) -> tuple[int, str]:
        res = self._run(
            self._tool("psql", [*self._conn_args(), "--dbname", "postgres", "--no-psqlrc", "-Atc", "show server_version_num; select version()"]),
            timeout=60, nice=False,
        )  # fmt: skip
        lines = res.stdout.strip().splitlines()
        return int(lines[0]), (lines[1] if len(lines) > 1 else "")

    def tool_version(self, tool: str = "pg_dump") -> str:
        res = self._run(self._tool(tool, ["--version"]), timeout=60, nice=False)
        return res.stdout.strip()

    def check_database(self, name: str) -> None:
        self._run(
            self._tool("psql", [*self._conn_args(), "--dbname", name, "--no-psqlrc", "-Atc", "select 1"]),
            timeout=60, nice=False,
        )  # fmt: skip

    def dump_database(self, name: str, remote_file: str) -> None:
        args = [*self._conn_args(), "--format=custom", f"--compress={self.cfg.compression}", "--no-password", "--dbname", name]
        if self.cfg.mode == "docker":
            self._run(self._tool("pg_dump", args), redirect_to=remote_file)
        else:
            self._run(self._tool("pg_dump", [*args, f"--file={remote_file}"]))

    def dump_globals(self, remote_file: str) -> None:
        args = [*self._conn_args(), "--globals-only", "--no-password"]
        if not self.cfg.globals_role_passwords:
            args.append("--no-role-passwords")
        self._run(self._tool("pg_dumpall", args), redirect_to=remote_file)


# ------------------------------------------------------------------------------------------- tunnel
def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextlib.contextmanager
def ssh_tunnel(ssh: SSHConfig, target_host: str, target_port: int) -> Iterator[int]:
    require_command_channel(ssh)  # a tunnel is a forwarding channel: never in Read-only Export mode
    port = _free_port()
    argv = [
        "ssh", *ssh_base_opts(ssh), "-N", "-o", "ExitOnForwardFailure=yes",
        "-L", f"127.0.0.1:{port}:{target_host}:{target_port}", "--", f"{ssh.username}@{ssh.host}",
    ]  # fmt: skip
    p = subprocess.Popen(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)  # noqa: S603
    try:
        for _ in range(100):
            if p.poll() is not None:
                err = (p.stderr.read().decode(errors="replace") if p.stderr else "")[-500:]
                raise CommandError(f"ssh tunnel failed: {err}", transient=True)
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), timeout=0.2):
                break
            time.sleep(0.1)
        else:
            raise CommandError("ssh tunnel did not come up", transient=True)
        yield port
    finally:
        p.terminate()
        with contextlib.suppress(Exception):
            p.wait(timeout=5)


def tunnel_dump(
    tool_dir: Path, port: int, cfg: PostgresConfig, password: str, name: str | None, out_file: Path, *, globals_only: bool = False,
    should_cancel: Callable[[], bool] | None = None,
) -> None:  # fmt: skip
    env = {"PGPASSWORD": password} if password else {}
    base = ["--host", "127.0.0.1", "--port", str(port), "--username", cfg.username, "--no-password"]
    if globals_only:
        argv = [str(tool_dir / "pg_dumpall"), *base, "--globals-only", *([] if cfg.globals_role_passwords else ["--no-role-passwords"])]
        with out_file.open("wb") as fh:
            res = run(argv, env=env, stdout_file=fh.fileno(), capture_stdout=False, should_cancel=should_cancel, timeout=3600)
    else:
        argv = [str(tool_dir / "pg_dump"), *base, "--format=custom", f"--compress={cfg.compression}", f"--file={out_file}", "--dbname", name or ""]
        res = run(argv, env=env, should_cancel=should_cancel, timeout=None)
    if not res.ok:
        raise CommandError(f"{Path(argv[0]).name} failed (exit {res.returncode}): {res.tail()}", res)


_VER = re.compile(r"(\d+)(?:\.(\d+))?")


def major_from_num(version_num: int) -> int:
    return version_num // 10000

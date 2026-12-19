"""OpenSSH subprocess integration with strict host-key verification.

Every remote command is built from validated configuration and quoted with shlex; there is no API that
accepts arbitrary command strings.
"""

from __future__ import annotations

import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ...core.config import SSHConfig
from ..proc import CmdResult, CommandError, run

# ssh exits 255 for connection-level failures
SSH_CONN_FAIL = 255


class ReadOnlyModeError(CommandError):
    """A remote command was requested for a server in Read-only Export mode. This is a programming error, never retried and never worked around."""


def require_command_channel(cfg: SSHConfig) -> None:
    if cfg.mode != "ssh":
        raise ReadOnlyModeError(f"remote commands are forbidden for {cfg.host}: connection mode is {cfg.mode} (SFTP only)")


def ssh_base_opts(cfg: SSHConfig, *, control: bool = False) -> list[str]:
    opts = [
        "-o", "BatchMode=yes",
        "-o", "StrictHostKeyChecking=yes",
        "-o", f"UserKnownHostsFile={cfg.known_hosts_path}",
        "-o", "GlobalKnownHostsFile=/dev/null",
        "-o", "IdentitiesOnly=yes",
        "-o", f"ConnectTimeout={cfg.connect_timeout}",
        "-o", "ServerAliveInterval=15",
        "-o", "ServerAliveCountMax=4",
        "-o", "PasswordAuthentication=no",
        "-o", "KbdInteractiveAuthentication=no",
        "-o", "ForwardAgent=no",
        "-o", "ForwardX11=no",
        "-o", "LogLevel=ERROR",
        "-i", cfg.private_key_path,
        "-p", str(cfg.port),
    ]  # fmt: skip
    return opts


def rsh_command(cfg: SSHConfig) -> str:
    """The value for rsync -e (a single string parsed by rsync, so quote each token)."""
    require_command_channel(cfg)
    return " ".join(shlex.quote(x) for x in ["ssh", *ssh_base_opts(cfg)])


@dataclass
class SSHClient:
    cfg: SSHConfig
    should_cancel: Callable[[], bool] | None = None

    def _argv(self, remote_cmd: str) -> list[str]:
        require_command_channel(self.cfg)
        return ["ssh", *ssh_base_opts(self.cfg), "--", f"{self.cfg.username}@{self.cfg.host}", remote_cmd]

    def exec(
        self,
        argv: list[str],
        *,
        stdin: str | None = None,
        timeout: float = 120,
        check: bool = True,
        on_line: Callable[[str, str], None] | None = None,
        capture_stdout: bool = True,
    ) -> CmdResult:
        """Run an argv (quoted for the remote shell) on the production host."""
        return self.exec_shell(
            " ".join(shlex.quote(a) for a in argv),
            stdin=stdin, timeout=timeout, check=check, on_line=on_line, capture_stdout=capture_stdout,
        )  # fmt: skip

    def exec_shell(
        self,
        script: str,
        *,
        stdin: str | None = None,
        timeout: float = 120,
        check: bool = True,
        on_line: Callable[[str, str], None] | None = None,
        capture_stdout: bool = True,
    ) -> CmdResult:
        """Run an internally-constructed script. Callers must shlex.quote every dynamic value."""
        res = run(
            self._argv(script),
            input_data=stdin,
            timeout=timeout,
            on_line=on_line,
            should_cancel=self.should_cancel,
            capture_stdout=capture_stdout,
        )
        if check and not res.ok:
            transient = (res.returncode == SSH_CONN_FAIL and ssh_failure_kind(res.stderr) == "network") or res.timed_out
            raise CommandError(
                f"remote command failed (exit {res.returncode}{', timeout' if res.timed_out else ''}): {res.tail()}",
                res,
                transient=transient,
            )
        return res

    def check_connection(self) -> CmdResult:
        return self.exec(["true"], timeout=self.cfg.connect_timeout + 15)


def scan_host_key(host: str, port: int, timeout: int = 15) -> list[dict[str, str]]:
    """ssh-keyscan + fingerprint, for the setup wizard ("trust on first use" must be confirmed by an admin)."""
    res = run(["ssh-keyscan", "-T", str(timeout), "-p", str(port), "--", host], timeout=timeout + 5)
    out: list[dict[str, str]] = []
    for line in res.stdout.splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        fp = run(["ssh-keygen", "-lf", "-"], input_data=line + "\n", timeout=10)
        if fp.ok:
            parts = fp.stdout.split()
            out.append({"known_hosts_line": line, "bits": parts[0], "fingerprint": parts[1], "type": parts[-1].strip("()")})
    return out


def write_known_hosts(path: Path, lines: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    path.write_text("\n".join(lines) + "\n")
    path.chmod(0o600)


def ssh_failure_kind(stderr: str) -> str:
    """Classify an ssh failure: hostkey (security, never retry) | auth | network (transient)."""
    t = stderr.lower()
    if "host key verification failed" in t or "remote host identification has changed" in t or "no matching host key" in t:
        return "hostkey"
    if "permission denied" in t or "no more authentication methods" in t:
        return "auth"
    return "network"

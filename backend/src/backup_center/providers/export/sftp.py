"""Read-only SFTP through the OpenSSH `sftp` binary in batch mode. Same key, same known_hosts and strict host-key checking as the SSH client.

There is no way to run a command through this module: only `ls`, `get` and `reget` are ever issued, with paths that were validated first.
Nothing here writes to, renames or removes anything on the remote side. Never falls back to the SSH command channel.
"""

from __future__ import annotations

import re
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ...core.config import SSHConfig
from ..proc import CommandError
from ..ssh.client import ssh_base_opts, ssh_failure_kind

SAFE_PATH = re.compile(r"^/exports(/[A-Za-z0-9][A-Za-z0-9_.-]{0,100}){0,4}\Z")
_LS = re.compile(r"^([\-dl])[rwxsStT-]{9}[.+@]?\s+(?:\d+|\?)\s+\S+\s+\S+\s+(\d+)\s+\w{3}\s+\d{1,2}\s+(?:\d{1,2}:\d{2}|\d{4})\s+(.+)$")


class RemoteMissing(CommandError):
    """The remote file or directory does not exist (an export that expired or was removed by local retention)."""


class HostKeyMismatch(CommandError):
    pass


class AuthRejected(CommandError):
    pass


@dataclass
class Entry:
    name: str
    size: int
    is_dir: bool


def check_local(p: Path) -> str:
    t = str(p)
    if any(c in t for c in '"\n\r\x00') or t.startswith("-"):
        raise ValueError("unsafe local path for an sftp batch command")
    return t


def check_path(p: str) -> str:
    if not SAFE_PATH.match(p) or ".." in p.split("/"):
        raise ValueError(f"refusing remote path {p!r}")
    return p


def sftp_opts(cfg: SSHConfig) -> list[str]:
    """ssh_base_opts, translated to sftp's spelling (-P for the port)."""
    out = list(ssh_base_opts(cfg))
    for i, a in enumerate(out):
        if a == "-p":
            out[i] = "-P"
    return out


def _classify(rc: int, stderr: str) -> CommandError:
    kind = ssh_failure_kind(stderr)
    t = stderr.lower()
    if kind == "hostkey":
        return HostKeyMismatch("SSH host key verification failed: the server's identity does not match the approved host key")
    if kind == "auth":
        return AuthRejected("the server rejected the export key (permission denied)")
    if "no such file" in t or "not found" in t:
        return RemoteMissing("the remote file or directory does not exist")
    return CommandError(f"sftp failed (exit {rc}): {stderr.strip()[-300:]}", transient=True)


class SftpClient:
    def __init__(self, cfg: SSHConfig, should_cancel: Callable[[], bool] | None = None):
        if cfg.mode != "read_only_export":
            raise ValueError("SftpClient is for read_only_export connections only")
        self.cfg = cfg
        self.should_cancel = should_cancel

    def _argv(self) -> list[str]:
        return ["sftp", *sftp_opts(self.cfg), "-b", "-", "--", f"{self.cfg.username}@{self.cfg.host}"]

    def _batch(self, commands: list[str], timeout: float) -> subprocess.CompletedProcess:
        p = subprocess.run(self._argv(), input="\n".join(commands) + "\n", capture_output=True, text=True, timeout=timeout, check=False)  # noqa: S603
        return p

    def ls(self, path: str, *, timeout: float = 60) -> list[Entry]:
        check_path(path)
        try:
            r = self._batch([f'ls -ln "{path}"'], timeout)
        except subprocess.TimeoutExpired as e:
            raise CommandError("sftp listing timed out", transient=True) from e
        if r.returncode != 0:
            raise _classify(r.returncode, r.stderr)
        out: list[Entry] = []
        for line in r.stdout.splitlines():
            m = _LS.match(line.strip())
            if not m:
                continue
            name = m.group(3).split("/")[-1]
            if name in (".", ".."):
                continue
            out.append(Entry(name, int(m.group(2)), m.group(1) == "d"))
        return out

    def stat_size(self, path: str) -> int:
        check_path(path)
        parent, _, name = path.rpartition("/")
        for e in self.ls(parent or "/exports"):
            if e.name == name and not e.is_dir:
                return e.size
        raise RemoteMissing(f"{path} does not exist")

    def read_small(self, path: str, max_bytes: int, *, timeout: float = 60) -> bytes:
        """A bounded read of a small document (manifest, status). The size is checked BEFORE anything is downloaded."""
        size = self.stat_size(path)
        if size > max_bytes:
            raise ValueError(f"{path} is {size} bytes (limit {max_bytes})")
        with tempfile.TemporaryDirectory(prefix="bc-sftp-") as d:
            dest = Path(d) / "f"
            try:
                r = self._batch([f'get "{check_path(path)}" "{check_local(dest)}"'], timeout)
            except subprocess.TimeoutExpired as e:
                raise CommandError("sftp download timed out", transient=True) from e
            if r.returncode != 0 or not dest.is_file():
                raise _classify(r.returncode, r.stderr)
            data = dest.read_bytes()
        if len(data) > max_bytes:
            raise ValueError(f"{path} grew beyond {max_bytes} bytes")
        return data

    def download(self, remote: str, local: Path, *, expect_size: int, on_progress: Callable[[int], None] | None = None, bwlimit_kbps: int | None = None, timeout: float | None = None) -> None:
        """Resumable download into `local` (a partial file). Continues an existing partial file with `reget`; the caller has already checked that the
        remote file still has the size in the manifest, and discards the partial file when it does not. Returns when `local` has `expect_size` bytes."""
        check_path(remote)
        local.parent.mkdir(parents=True, exist_ok=True)
        if local.exists() and local.stat().st_size > expect_size:
            local.unlink()  # a partial file larger than the artifact cannot belong to it
        cmd = f'reget "{remote}" "{check_local(local)}"' if local.exists() and local.stat().st_size > 0 else f'get "{remote}" "{check_local(local)}"'
        argv = ["sftp", *sftp_opts(self.cfg), *(["-l", str(int(bwlimit_kbps * 8))] if bwlimit_kbps else []), "-b", "-", "--", f"{self.cfg.username}@{self.cfg.host}"]
        proc = subprocess.Popen(argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)  # noqa: S603
        err_box: list[str] = []
        t = threading.Thread(target=lambda: err_box.append(proc.stderr.read() if proc.stderr else ""), daemon=True)
        t.start()
        assert proc.stdin
        proc.stdin.write(cmd + "\n")
        proc.stdin.close()
        start = time.monotonic()
        try:
            while proc.poll() is None:
                if self.should_cancel and self.should_cancel():
                    proc.kill()
                    proc.wait()
                    raise InterruptedError("cancelled")
                if timeout and time.monotonic() - start > timeout:
                    proc.kill()
                    proc.wait()
                    raise CommandError("sftp download exceeded its time limit", transient=True)
                if on_progress and local.exists():
                    on_progress(local.stat().st_size)
                time.sleep(0.5)
        finally:
            if proc.poll() is None:
                proc.kill()
        t.join(timeout=5)
        if proc.returncode != 0:
            raise _classify(proc.returncode, "".join(err_box))
        if on_progress and local.exists():
            on_progress(local.stat().st_size)

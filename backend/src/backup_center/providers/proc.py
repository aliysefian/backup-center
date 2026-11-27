"""Safe subprocess execution: argv only (never a shell), timeouts, cancellation, streaming, redaction."""

from __future__ import annotations

import os
import selectors
import signal
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from ..core.logging import redact


class CommandError(RuntimeError):
    def __init__(self, msg: str, result: CmdResult | None = None, transient: bool = False):
        super().__init__(msg)
        self.result = result
        self.transient = transient


class Cancelled(RuntimeError):
    pass


@dataclass
class CmdResult:
    argv: list[str]
    returncode: int
    stdout: str
    stderr: str
    duration: float
    timed_out: bool = False
    extra: dict = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out

    def tail(self, n: int = 2000) -> str:
        return redact((self.stderr or self.stdout)[-n:].strip())


MAX_CAPTURE = 4 * 1024 * 1024


def run(
    argv: list[str],
    *,
    input_data: str | None = None,
    timeout: float | None = None,
    env: dict[str, str] | None = None,
    on_line: Callable[[str, str], None] | None = None,  # (stream, line)
    should_cancel: Callable[[], bool] | None = None,
    cwd: str | None = None,
    capture_stdout: bool = True,
    stdout_file: int | None = None,
) -> CmdResult:
    """Run argv. Raises Cancelled when should_cancel() turns true (process group is killed)."""
    full_env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "LANG": "C.UTF-8", "HOME": os.environ.get("HOME", "/tmp")}  # noqa: S108
    if env:
        full_env.update(env)
    start = time.monotonic()
    p = subprocess.Popen(  # noqa: S603
        argv,
        stdin=subprocess.PIPE if input_data is not None else subprocess.DEVNULL,
        stdout=stdout_file if stdout_file is not None else subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=full_env,
        cwd=cwd,
        start_new_session=True,
    )
    if input_data is not None and p.stdin:
        try:
            p.stdin.write(input_data.encode())
            p.stdin.close()
        except BrokenPipeError:
            pass
    sel = selectors.DefaultSelector()
    bufs: dict[str, bytearray] = {"stdout": bytearray(), "stderr": bytearray()}
    partial: dict[str, bytes] = {"stdout": b"", "stderr": b""}
    if p.stdout:
        sel.register(p.stdout, selectors.EVENT_READ, "stdout")
    if p.stderr:
        sel.register(p.stderr, selectors.EVENT_READ, "stderr")
    timed_out = cancelled = False

    def kill() -> None:
        try:
            os.killpg(p.pid, signal.SIGTERM)
            time.sleep(0.5)
            os.killpg(p.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass

    while sel.get_map():
        for key, _ in sel.select(timeout=0.5):
            chunk = os.read(key.fd, 65536)
            name = key.data
            if not chunk:
                sel.unregister(key.fileobj)
                if partial[name] and on_line:
                    on_line(name, partial[name].decode(errors="replace"))
                partial[name] = b""
                continue
            if capture_stdout or name == "stderr":
                if len(bufs[name]) < MAX_CAPTURE:
                    bufs[name].extend(chunk)
            if on_line:
                data = partial[name] + chunk
                # rsync progress uses \r; treat both as line breaks
                parts = data.replace(b"\r", b"\n").split(b"\n")
                partial[name] = parts.pop()
                for ln in parts:
                    if ln:
                        on_line(name, ln.decode(errors="replace"))
        if should_cancel and should_cancel():
            cancelled = True
            kill()
            break
        if timeout and time.monotonic() - start > timeout:
            timed_out = True
            kill()
            break
    try:
        p.wait(timeout=10)
    except subprocess.TimeoutExpired:
        kill()
        p.wait()
    finally:
        for s in (p.stdout, p.stderr):
            if s:
                s.close()
    if cancelled:
        raise Cancelled("cancelled")
    return CmdResult(
        argv=argv,
        returncode=p.returncode if p.returncode is not None else -1,
        stdout=bufs["stdout"].decode(errors="replace"),
        stderr=bufs["stderr"].decode(errors="replace"),
        duration=time.monotonic() - start,
        timed_out=timed_out,
    )

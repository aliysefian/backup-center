"""Small helpers: subprocess with streaming to a file, hashing, atomic writes, redaction. Standard library only."""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,100}\Z")


class ExportError(Exception):
    """A failure with a sanitized category (shown in status documents); `detail` stays in the local log only."""

    def __init__(self, category: str, message: str, *, transient: bool = False):
        super().__init__(message)
        self.category = category
        self.transient = transient


def now() -> datetime:
    return datetime.now(UTC)


def iso(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def new_export_id() -> str:
    return now().strftime("%Y%m%dT%H%M%SZ") + "-" + secrets.token_hex(4)


EXPORT_ID_RE = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{8}\Z")


def sha256_file(p: Path, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        while b := f.read(chunk):
            h.update(b)
    return h.hexdigest()


def atomic_write(path: Path, data: str | bytes, mode: int = 0o644) -> None:
    """Write next to the target and rename: a reader sees the old or the new document, never a partial one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=path.suffix)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data if isinstance(data, bytes) else data.encode())
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def write_json(path: Path, obj: Any, mode: int = 0o644) -> None:
    atomic_write(path, json.dumps(obj, indent=1, sort_keys=True) + "\n", mode)


_SECRETISH = re.compile(r"(?i)\b(password|passwd|secret|token|PGPASSWORD)(\s*[=:]\s*)\S+")


def redact(text: str, *secrets_: str) -> str:
    for s in secrets_:
        if s:
            text = text.replace(s, "***")
    return _SECRETISH.sub(lambda m: f"{m.group(1)}{m.group(2)}***", text)


def run(argv: list[str], *, env: dict[str, str] | None = None, stdin_path: Path | None = None, stdout_path: Path | None = None, timeout: float = 3600, deadline: float | None = None,
        input_bytes: bytes | None = None, secrets_: tuple[str, ...] = ()) -> tuple[int, bytes, str]:  # fmt: skip
    """Run an argv (never a shell). stdout goes to `stdout_path` (streamed, for dumps) or is captured. stderr is captured, tail only, redacted."""
    if deadline is not None:
        timeout = max(1.0, min(timeout, deadline - time.monotonic()))
    full_env = {"PATH": os.environ.get("PATH", "/usr/sbin:/usr/bin:/sbin:/bin"), "LANG": "C.UTF-8", **(env or {})}
    stdin = open(stdin_path, "rb") if stdin_path else (subprocess.PIPE if input_bytes is not None else subprocess.DEVNULL)  # noqa: SIM115
    out = open(stdout_path, "wb") if stdout_path else subprocess.PIPE  # noqa: SIM115
    try:
        p = subprocess.Popen(argv, stdin=stdin, stdout=out, stderr=subprocess.PIPE, env=full_env, close_fds=True)  # noqa: S603
        try:
            so, se = p.communicate(input=input_bytes, timeout=timeout)
        except subprocess.TimeoutExpired:
            p.kill()
            p.communicate()
            raise ExportError("timeout", f"{argv[0]} exceeded {timeout:.0f}s", transient=True) from None
    finally:
        if stdin_path:
            stdin.close()  # type: ignore[union-attr]
        if stdout_path:
            out.close()  # type: ignore[union-attr]
    return p.returncode, so or b"", redact(se.decode(errors="replace")[-1500:], *secrets_)

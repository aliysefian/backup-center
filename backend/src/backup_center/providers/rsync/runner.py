"""Rsync over SSH. Never uses --delete against the production source; only mirrors into local staging."""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from ...core.config import DirectoryConfig, SSHConfig
from ..proc import CommandError, run
from ..ssh.client import rsh_command

_PROGRESS = re.compile(r"^\s*([\d,]+)\s+(\d+)%\s+([\d.]+\w+/s)")
_STAT_TOTAL = re.compile(r"Total transferred file size:\s*([\d,]+)")
_STAT_FILES = re.compile(r"Number of regular files transferred:\s*([\d,]+)")
_STAT_TOTALFILES = re.compile(r"Number of files:\s*([\d,]+)")


@dataclass
class RsyncStats:
    transferred_bytes: int = 0
    files_transferred: int = 0
    total_files: int = 0


def _num(s: str) -> int:
    return int(s.replace(",", ""))


def build_args(ssh: SSHConfig, d: DirectoryConfig, dest: Path, *, dry_run: bool, progress: bool, force_checksum: bool = False) -> list[str]:
    args = [
        "rsync", "-rtD", "--perms", "--times", "--partial", "--partial-dir=.rsync-partial",
        "--delete-delay", "--stats", "--no-human-readable", "--protect-args",
        f"--timeout={d.timeout_seconds}", "-e", rsh_command(ssh), "--no-owner", "--no-group",
    ]  # fmt: skip
    # --delete-delay only ever removes files in the *local* mirror (destination); production is read-only.
    if d.symlinks == "preserve_safe":
        args += ["--links", "--safe-links"]
    # "skip": symlinks are not transferred
    if d.bandwidth_limit_kbps:
        args += [f"--bwlimit={d.bandwidth_limit_kbps}"]
    for ex in d.excludes:
        args += ["--exclude", ex]
    if force_checksum:
        args += ["--checksum"]  # re-verify every file by content (after a previous integrity failure)
    if dry_run:
        args += ["--dry-run"]
    elif progress:
        args += ["--info=progress2", "--outbuf=L"]
    args += ["--", f"{ssh.username}@{ssh.host}:{d.remote_path}", str(dest) + "/"]
    return args


def parse_stats(out: str) -> RsyncStats:
    st = RsyncStats()
    if m := _STAT_TOTAL.search(out):
        st.transferred_bytes = _num(m.group(1))
    if m := _STAT_FILES.search(out):
        st.files_transferred = _num(m.group(1))
    if m := _STAT_TOTALFILES.search(out):
        st.total_files = _num(m.group(1))
    return st


def sync(
    ssh: SSHConfig,
    d: DirectoryConfig,
    dest: Path,
    *,
    on_progress: Callable[[int, int | None, float | None], None] | None = None,
    should_cancel: Callable[[], bool] | None = None,
    log: Callable[[str, str], None] | None = None,
    force_checksum: bool = False,
) -> RsyncStats:
    """Mirror remote dir into `dest` (resumable). Reports (bytes_done, bytes_total|None, speed_bps)."""
    dest.mkdir(parents=True, exist_ok=True)
    # exact amount of data to move, from a dry run: lets us show real progress instead of a guess
    dry = run(build_args(ssh, d, dest, dry_run=True, progress=False, force_checksum=force_checksum), timeout=d.timeout_seconds + 60, should_cancel=should_cancel)
    total: int | None = None
    if dry.ok:
        total = parse_stats(dry.stdout).transferred_bytes
    elif dry.returncode in (23, 24):
        total = None
    else:
        raise CommandError(f"rsync dry-run failed (exit {dry.returncode}): {dry.tail()}", dry, transient=dry.returncode in (10, 12, 30, 35, 255))

    done = 0

    def on_line(stream: str, line: str) -> None:
        nonlocal done
        if stream == "stdout" and (m := _PROGRESS.match(line)):
            done = _num(m.group(1))
            if on_progress:
                on_progress(done, total, _parse_speed(m.group(3)))

    res = run(
        build_args(ssh, d, dest, dry_run=False, progress=True, force_checksum=force_checksum),
        timeout=None, on_line=on_line, should_cancel=should_cancel,
    )  # fmt: skip
    if res.returncode not in (0, 24):  # 24: source files vanished during transfer (handled by stability check)
        transient = res.returncode in (10, 12, 30, 35, 255) or "connection unexpectedly closed" in res.stderr
        raise CommandError(f"rsync failed (exit {res.returncode}): {res.tail()}", res, transient=transient)
    st = parse_stats(res.stdout)
    if on_progress:
        on_progress(st.transferred_bytes, total if total is not None else st.transferred_bytes, None)
    return st


def _parse_speed(s: str) -> float | None:
    m = re.match(r"([\d.]+)(\w+)/s", s)
    if not m:
        return None
    mult = {"B": 1, "kB": 1e3, "KB": 1e3, "MB": 1e6, "GB": 1e9, "TB": 1e12}.get(m.group(2), 1)
    return float(m.group(1)) * mult


def pull_files(
    ssh: SSHConfig,
    remote_dir: str,
    names: list[str],
    dest: Path,
    *,
    should_cancel: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int | None, float | None], None] | None = None,
    total: int | None = None,
    timeout: float | None = None,
    bwlimit_kbps: int | None = None,
) -> RsyncStats:
    """Fetch exact finalized files (no globbing, no deletion) from the per-job remote staging dir."""
    dest.mkdir(parents=True, exist_ok=True)
    args = [
        "rsync", "-t", "--partial", "--partial-dir=.rsync-partial", "--stats", "--no-human-readable",
        "--protect-args", "--timeout=300", "-e", rsh_command(ssh), "--info=progress2", "--outbuf=L",
        "--files-from=-", "--", f"{ssh.username}@{ssh.host}:{remote_dir.rstrip('/')}/", str(dest) + "/",
    ]  # fmt: skip
    if bwlimit_kbps:
        args.insert(1, f"--bwlimit={int(bwlimit_kbps)}")

    def on_line(stream: str, line: str) -> None:
        if stream == "stdout" and (m := _PROGRESS.match(line)) and on_progress:
            on_progress(_num(m.group(1)), total, _parse_speed(m.group(3)))

    res = run(args, input_data="\n".join(names) + "\n", on_line=on_line, should_cancel=should_cancel, timeout=timeout)
    if res.returncode != 0:
        raise CommandError(
            f"rsync (artifacts) failed (exit {res.returncode}): {res.tail()}", res,
            transient=res.returncode in (10, 12, 30, 35, 255) or res.timed_out,
        )  # fmt: skip
    return parse_stats(res.stdout)


def push_files(
    ssh: SSHConfig,
    local_dir: Path,
    names: list[str],
    remote_dir: str,
    *,
    should_cancel: Callable[[], bool] | None = None,
    on_progress: Callable[[int, int | None, float | None], None] | None = None,
    timeout: float | None = None,
) -> RsyncStats:
    """Copy exact local files to a directory on a *restore host* (never to a production source). Resumable, no deletion, no globbing."""
    args = [
        "rsync", "-t", "--partial", "--partial-dir=.rsync-partial", "--stats", "--no-human-readable", "--protect-args", "--timeout=300",
        "-e", rsh_command(ssh), "--info=progress2", "--outbuf=L", "--files-from=-", "--", str(local_dir).rstrip("/") + "/", f"{ssh.username}@{ssh.host}:{remote_dir.rstrip('/')}/",
    ]  # fmt: skip

    def on_line(stream: str, line: str) -> None:
        if stream == "stdout" and (m := _PROGRESS.match(line)) and on_progress:
            on_progress(_num(m.group(1)), None, _parse_speed(m.group(3)))

    res = run(args, input_data="\n".join(names) + "\n", on_line=on_line, should_cancel=should_cancel, timeout=timeout)
    if res.returncode != 0:
        raise CommandError(f"rsync (push) failed (exit {res.returncode}): {res.tail()}", res, transient=res.returncode in (10, 12, 30, 35, 255) or res.timed_out)
    return parse_stats(res.stdout)


_LIST = re.compile(r"^([-dlcbps][rwxsStT-]{9})\s+([\d,]+)\s+(\d{4}/\d\d/\d\d \d\d:\d\d:\d\d)\s(.*)$")


def list_files(
    ssh: SSHConfig, d: DirectoryConfig, should_cancel: Callable[[], bool] | None = None
) -> dict[str, tuple[int, str]]:
    """Source inventory via `rsync --list-only` using the same filter rules as the transfer.
    Returns {relative_path: (size, mtime)} for regular files."""
    args = [
        "rsync", "-r", "--list-only", "--no-human-readable", "--protect-args", f"--timeout={d.timeout_seconds}",
        "-e", rsh_command(ssh),
    ]  # fmt: skip
    if d.symlinks == "preserve_safe":
        args += ["--links", "--safe-links"]
    for ex in d.excludes:
        args += ["--exclude", ex]
    args += ["--", f"{ssh.username}@{ssh.host}:{d.remote_path}"]
    res = run(args, timeout=d.timeout_seconds * 4, should_cancel=should_cancel)
    if res.returncode not in (0, 23, 24):
        raise CommandError(f"rsync --list-only failed (exit {res.returncode}): {res.tail()}", res, transient=res.returncode in (10, 12, 30, 35, 255))
    out: dict[str, tuple[int, str]] = {}
    for line in res.stdout.splitlines():
        m = _LIST.match(line)
        if m and m.group(1)[0] == "-":
            out[m.group(4)] = (_num(m.group(2)), m.group(3))
    if res.returncode == 23 and not out and "No such file" in res.stderr + res.stdout:
        raise CommandError(f"remote directory {d.remote_path} does not exist or is unreadable: {res.tail(300)}", res)
    return out

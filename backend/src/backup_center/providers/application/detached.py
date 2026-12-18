"""Detached remote jobs: a command started under `nohup setsid` + `flock` that writes `<tag>.pid`, `<tag>.log` and (atomically) `<tag>.exit`
in a private directory, so any later SSH session or worker can find out whether it is running, finished (and how) or gone.

For output-producing commands (pg_dump) the output goes to `<final>.partial` and is renamed to `<final>` only when the command exited 0 and the
file is not empty: a partially written file can never look like a finished artifact, whatever happens to the connection or the worker.
"""

from __future__ import annotations

import shlex
from typing import Any

from ...core.logging import redact
from ..proc import CommandError
from ..ssh.client import SSHClient

EXIT_LOCKED = 75
EXIT_EMPTY = 98


def launch(
    ssh: SSHClient, argv: list[str], exec_dir: str, tag: str, lock: str, *, output: str | None = None, secret_stdin: str | None = None,
    secret_env: str = "PGPASSWORD", wait_seconds: int = 20,  # noqa: S107 (the NAME of an environment variable)
) -> str:  # fmt: skip
    """Start `argv`. Returns `started` | `locked` (the flock is held) | `unconfirmed` (no pid file seen: state unknown, caller must reconcile).
    `secret_stdin` is read by the remote shell from stdin into the environment variable `secret_env`: it never appears in an argv or on disk."""
    t = f"{exec_dir}/{tag}"
    cmd = " ".join(shlex.quote(a) for a in argv)
    if output:
        run = (
            f"{cmd} > {shlex.quote(output + '.partial')} 2> {shlex.quote(t + '.log')}; rc=$?; "
            f"if [ $rc -eq 0 ]; then if [ -s {shlex.quote(output + '.partial')} ]; then mv {shlex.quote(output + '.partial')} {shlex.quote(output)}; else rc={EXIT_EMPTY}; fi; fi; "
        )
    else:
        run = f"{cmd} > {shlex.quote(t + '.log')} 2>&1; rc=$?; "
    inner = (
        f"exec 9>>{shlex.quote(lock)} || exit 74; "
        f"flock -n 9 || {{ echo {EXIT_LOCKED} > {shlex.quote(t + '.exit')}; exit {EXIT_LOCKED}; }}; "
        f"echo $$ > {shlex.quote(t + '.pid.tmp')} && mv {shlex.quote(t + '.pid.tmp')} {shlex.quote(t + '.pid')}; "
        f"{run}"
        f"echo $rc > {shlex.quote(t + '.exit.tmp')} && mv {shlex.quote(t + '.exit.tmp')} {shlex.quote(t + '.exit')}; exit $rc"
    )
    read = f"IFS= read -r {secret_env}; export {secret_env}; " if secret_stdin is not None else ""
    script = (
        f"umask 077; {read}cd / && nohup setsid sh -c {shlex.quote(inner)} </dev/null >/dev/null 2>&1 & "
        f"i=0; while [ $i -lt {wait_seconds * 2} ]; do "
        f"if [ -s {shlex.quote(t + '.exit')} ]; then echo \"exit $(cat {shlex.quote(t + '.exit')})\"; exit 0; fi; "
        f"if [ -s {shlex.quote(t + '.pid')} ]; then echo started; exit 0; fi; i=$((i+1)); sleep 0.5; done; echo unconfirmed"
    )
    out = ssh.exec_shell(script, stdin=(secret_stdin + "\n") if secret_stdin is not None else None, timeout=wait_seconds + 60).stdout.strip().splitlines()
    last = out[-1] if out else "unconfirmed"
    if last == f"exit {EXIT_LOCKED}":
        return "locked"
    return "started" if last == "started" or last.startswith("exit ") else "unconfirmed"


def probe(ssh: SSHClient, exec_dir: str, tag: str) -> dict[str, Any]:
    """{state: finished|running|dead|nostart, exit_code?}. Connection problems raise (transient CommandError): never a guess."""
    t = f"{exec_dir}/{tag}"
    q = shlex.quote
    script = (
        f"if [ -s {q(t + '.exit')} ]; then echo \"finished $(cat {q(t + '.exit')})\"; exit 0; fi; "
        f"pid=$(cat {q(t + '.pid')} 2>/dev/null); "
        f"if [ -n \"$pid\" ]; then "
        f"if kill -0 \"$pid\" 2>/dev/null && tr '\\000' ' ' < /proc/$pid/cmdline 2>/dev/null | grep -q -F -- {q(t + '.exit')}; then echo running; else "
        f"if [ -s {q(t + '.exit')} ]; then echo \"finished $(cat {q(t + '.exit')})\"; else echo dead; fi; fi; "
        f"else echo nostart; fi"
    )
    line = ssh.exec_shell(script, timeout=60).stdout.strip().splitlines()
    if not line:
        raise CommandError("empty probe answer", transient=True)
    parts = line[-1].split()
    if parts[0] == "finished":
        return {"state": "finished", "exit_code": int(parts[1]) if len(parts) > 1 and parts[1].lstrip("-").isdigit() else -1}
    if parts[0] in ("running", "dead", "nostart"):
        return {"state": parts[0]}
    raise CommandError(f"unexpected probe answer {line[-1]!r}", transient=True)


def tail_log(ssh: SSHClient, exec_dir: str, tag: str, lines: int = 15) -> str:
    res = ssh.exec_shell(f"tail -n {int(lines)} -- {shlex.quote(f'{exec_dir}/{tag}.log')} 2>/dev/null", check=False, timeout=60)
    return redact(res.stdout.strip())[-3000:]


def reset(ssh: SSHClient, exec_dir: str, tag: str, output: str | None = None) -> None:
    """Forget a dead run (pid/exit/log and the partial output) before starting it again. Never touches a finished artifact."""
    files = [f"{exec_dir}/{tag}.{ext}" for ext in ("pid", "pid.tmp", "exit", "exit.tmp")] + ([output + ".partial"] if output else [])
    ssh.exec_shell("rm -f -- " + " ".join(shlex.quote(f) for f in files), check=False, timeout=30)


def sha256(ssh: SSHClient, path: str) -> str:
    """SHA-256 of a file on the host (lowered CPU/IO priority)."""
    q = shlex.quote(path)
    script = f"if command -v ionice >/dev/null 2>&1; then nice -n 10 ionice -c2 -n7 sha256sum -- {q}; else nice -n 10 sha256sum -- {q}; fi"
    out = ssh.exec_shell(script, timeout=24 * 3600).stdout.split()
    if not out or len(out[0]) != 64:
        raise CommandError(f"could not checksum {path}")
    return out[0]

"""Remote operations for the GitLab provider. Every command is an argv quoted by SSHClient; every dynamic value is validated
or generated here. The only free text that reaches the host is the validated configuration."""

from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from typing import Any

from ....core.config import GitLabConfig
from ....core.logging import redact
from ...proc import CommandError
from ...ssh.client import SSHClient

BACKUP_NAME_RE = re.compile(r"^bc[0-9a-f]{12}$")  # BACKUP=<name>: also the identity of the artifact
ARTIFACT_SUFFIX = "_gitlab_backup.tar"
_EXEC_DIR_RE = re.compile(r"^/[A-Za-z0-9_./-]+/bc-[0-9a-f-]{36}$")


def backup_name(execution_id: str) -> str:
    """Stable, GitLab-safe name derived from the execution id: the archive is `<name>_gitlab_backup.tar`."""
    return "bc" + execution_id.replace("-", "")[:12]


def lock_path(remote_tmp_dir: str, source_id: str) -> str:
    return f"{remote_tmp_dir.rstrip('/')}/bc-gitlab-{source_id}.lock"


@dataclass
class Target:
    """How to run a command inside the GitLab container."""

    cfg: GitLabConfig

    def container_argv(self, *cmd: str) -> list[str]:
        c = self.cfg
        if c.deployment == "docker":
            assert c.container
            return ["docker", "exec", c.container, *cmd]
        argv = ["docker", "compose"]
        if c.compose_project:
            argv += ["-p", c.compose_project]
        if c.compose_project_directory:
            argv += ["--project-directory", c.compose_project_directory]
        assert c.compose_file and c.compose_service
        argv += ["-f", c.compose_file, "exec", "-T", c.compose_service, *cmd]
        return argv


def resolve_container(ssh: SSHClient, cfg: GitLabConfig) -> str:
    """Container id/name used for docker inspect / docker top / docker cp."""
    if cfg.deployment == "docker":
        assert cfg.container
        return cfg.container
    argv = ["docker", "compose"]
    if cfg.compose_project:
        argv += ["-p", cfg.compose_project]
    if cfg.compose_project_directory:
        argv += ["--project-directory", cfg.compose_project_directory]
    assert cfg.compose_file and cfg.compose_service
    argv += ["-f", cfg.compose_file, "ps", "-q", cfg.compose_service]
    out = ssh.exec(argv, timeout=60).stdout.strip().splitlines()
    if not out or not re.fullmatch(r"[0-9a-f]{12,64}", out[0].strip()):
        raise CommandError(f"compose service {cfg.compose_service!r} has no running container")
    return out[0].strip()


def ensure_dir(ssh: SSHClient, path: str) -> None:
    """Create (never delete) the execution directory: a retry must find the pid/exit files of the running generation."""
    ssh.exec_shell(f"mkdir -p -m 700 -- {shlex.quote(path)}", timeout=60)


def remove_exec_dir(ssh: SSHClient, path: str) -> None:
    if not _EXEC_DIR_RE.match(path):
        raise ValueError(f"refusing to delete unexpected remote path {path!r}")
    ssh.exec_shell(f"rm -rf -- {shlex.quote(path)}", timeout=300, check=False)


def generation_argv(target: Target, name: str) -> list[str]:
    c = target.cfg
    if not BACKUP_NAME_RE.match(name):
        raise ValueError("invalid backup name")
    args = ["gitlab-backup", "create", f"BACKUP={name}", "CRON=1"]
    if c.strategy == "copy":
        args.append("STRATEGY=copy")
    if c.skip:
        args.append("SKIP=" + ",".join(c.skip))
    return target.container_argv(*args)


def launch_generation(ssh: SSHClient, argv: list[str], exec_dir: str, lock: str, *, wait_seconds: int = 20) -> str:
    """Start the generation detached from the SSH session (nohup + setsid) under a remote flock. Returns the observed state
    (`started` | `locked` | `unconfirmed`). The wrapper writes `pid` and, when it ends, `exit` (atomically), so the state can be
    reconciled after any loss of the connection."""
    d = shlex.quote(exec_dir)
    cmd = " ".join(shlex.quote(a) for a in argv)
    inner = (
        f"exec 9>>{shlex.quote(lock)} || exit 74; "
        f"flock -n 9 || {{ echo 75 > {d}/exit; exit 75; }}; "
        f"echo $$ > {d}/pid.tmp && mv {d}/pid.tmp {d}/pid; "
        f"{cmd} > {d}/gitlab-backup.log 2>&1; rc=$?; "
        f"echo $rc > {d}/exit.tmp && mv {d}/exit.tmp {d}/exit; exit $rc"
    )
    script = (
        f"umask 077; cd / && nohup setsid sh -c {shlex.quote(inner)} </dev/null >/dev/null 2>&1 & "
        f"i=0; while [ $i -lt {wait_seconds * 2} ]; do "
        f"if [ -s {d}/exit ]; then echo \"exit $(cat {d}/exit)\"; exit 0; fi; "
        f"if [ -s {d}/pid ]; then echo started; exit 0; fi; i=$((i+1)); sleep 0.5; done; echo unconfirmed"
    )
    out = ssh.exec_shell(script, timeout=wait_seconds + 60).stdout.strip().splitlines()
    last = out[-1] if out else "unconfirmed"
    if last == "exit 75":
        return "locked"
    return "started" if last == "started" or last.startswith("exit ") else "unconfirmed"


def probe(ssh: SSHClient, exec_dir: str, name: str) -> dict[str, Any]:
    """Reconcile the detached generation. Returns {state: finished|running|dead|nostart, exit_code?}. Only a *confirmed* answer is
    returned; connection problems raise (CommandError, transient) so the caller never guesses."""
    d = shlex.quote(exec_dir)
    script = (
        f"if [ -s {d}/exit ]; then echo \"finished $(cat {d}/exit)\"; exit 0; fi; "
        f"pid=$(cat {d}/pid 2>/dev/null); "
        f"if [ -n \"$pid\" ]; then "
        f"if kill -0 \"$pid\" 2>/dev/null && tr '\\000' ' ' < /proc/$pid/cmdline 2>/dev/null | grep -q -- {shlex.quote(name)}; then echo running; else "
        f"if [ -s {d}/exit ]; then echo \"finished $(cat {d}/exit)\"; else echo dead; fi; fi; "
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


def container_runs(ssh: SSHClient, container: str, needle: str | None = None) -> list[str]:
    """Processes in the container that belong to a GitLab backup (`docker top`, no tool needed inside the image).
    With `needle`, only the ones mentioning it (the BACKUP=<name> of one execution)."""
    res = ssh.exec(["docker", "top", container, "-eo", "pid,args"], timeout=60, check=False)
    if not res.ok:
        raise CommandError(f"docker top failed: {res.tail(300)}", res, transient=res.returncode == 255)
    out = []
    for ln in res.stdout.splitlines()[1:]:
        low = ln.lower()
        if needle is not None:
            if needle in ln:
                out.append(ln.strip())
        elif ("gitlab:backup" in low or "gitlab-backup" in low) and "docker top" not in low:
            out.append(ln.strip())
    return out


def tail_log(ssh: SSHClient, exec_dir: str, lines: int = 15) -> str:
    res = ssh.exec_shell(f"tail -n {int(lines)} -- {shlex.quote(exec_dir)}/gitlab-backup.log 2>/dev/null", check=False, timeout=60)
    return redact(res.stdout.strip())[-3000:]

"""Level 3: restore a GitLab backup into an isolated, throwaway GitLab on a separate host and validate what came back.

Isolation guarantees (all enforced here, none left to the administrator's configuration):
* the restore host is a different registered source, a different SSH endpoint and a different Docker engine than production;
* the container runs with `--network none`: no outgoing e-mail, webhooks, CI/CD runners, integrations, no route to the production
  database or object storage, and no published ports;
* every object it creates is named `bc-restore-<id>` and only those are removed afterwards;
* production credentials never leave the worker: only `gitlab-secrets.json` of the backup is placed inside the throwaway container.
"""

from __future__ import annotations

import re
import shlex
import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ....core.config import GitLabConfig, RestoreVerificationConfig, SSHConfig
from ....core.logging import redact
from ...proc import CommandError, run
from ...rsync import runner as rsync
from ...ssh.client import SSHClient

_SAFE_NAME = re.compile(r"^bc-restore-[0-9a-f]{12}$")
_SAFE_WORKDIR = re.compile(r"^/[A-Za-z0-9_./-]+/bc-restore-[0-9a-f]{12}$")
SANITIZED_OMNIBUS = (
    "external_url 'http://bc-restore.invalid'; letsencrypt['enable']=false; prometheus_monitoring['enable']=false; "
    "gitlab_rails['smtp_enable']=false; gitlab_rails['gitlab_email_enabled']=false; gitlab_rails['incoming_email_enabled']=false; "
    "gitlab_rails['usage_ping_enabled']=false; gitlab_rails['gitlab_shell_ssh_port']=22"
)
COUNT_SQL = "SELECT (SELECT count(*) FROM users), (SELECT count(*) FROM projects), (SELECT count(*) FROM issues), (SELECT count(*) FROM merge_requests)"
RUNNER_RUBY = (
    "ps = ENV['BC_PATHS'].to_s.split(','); ps.each { |p| pr = Project.find_by_full_path(p); "
    "puts [p, !pr.nil?, (pr && pr.repository.exists?), (pr ? (pr.repository.commit_count rescue -1) : -1)].join('|') }"
)


class RestoreFailed(Exception):
    def __init__(self, msg: str, report: dict[str, Any]):
        super().__init__(msg)
        self.report = report


def image_for(app: GitLabConfig, rv: RestoreVerificationConfig, application: dict[str, Any]) -> str:
    if rv.image:
        return rv.image
    ed, ver = str(application.get("edition") or "").lower(), str(application.get("backup_version") or application.get("version") or "").split("-")[0]
    if ed not in ("ce", "ee") or not re.match(r"^\d+\.\d+\.\d+$", ver):
        raise ValueError("the exact GitLab version/edition of this backup is unknown: set restore_verification.image explicitly")
    return f"gitlab/gitlab-{ed}:{ver}-{ed}.0"


def engine_id(ssh: SSHClient) -> str:
    return ssh.exec(["docker", "info", "--format", "{{.ID}}"], timeout=60).stdout.strip()


def assert_isolated(prod_ssh_cfg: SSHConfig, prod: SSHClient, host_cfg: SSHConfig, host: SSHClient) -> None:
    """Refuse to continue unless the restore host is provably not production."""
    if (prod_ssh_cfg.host.lower(), prod_ssh_cfg.port) == (host_cfg.host.lower(), host_cfg.port):
        raise ValueError("the restore host is the production host: refusing to restore")
    a, b = engine_id(prod), engine_id(host)
    if not a or not b or a == b:
        raise ValueError("the restore host shares its Docker engine with production (or its identity is unknown): refusing to restore")


def _d(ssh: SSHClient, *argv: str, timeout: float = 120, check: bool = True, stdin: str | None = None) -> Any:
    return ssh.exec(list(argv), timeout=timeout, check=check, stdin=stdin)


def wait_ready(ssh: SSHClient, name: str, timeout: int, should_cancel: Callable[[], bool] | None, sleep: Callable[[float], None] = time.sleep) -> float:
    t0 = time.monotonic()
    while time.monotonic() - t0 < timeout:
        if should_cancel and should_cancel():
            raise InterruptedError("cancelled")
        r = ssh.exec(["docker", "inspect", "--format", "{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}|{{.State.Running}}", name], check=False, timeout=60)
        health, _, running = r.stdout.strip().partition("|")
        if r.ok and running == "true":
            if health == "healthy":
                return time.monotonic() - t0
            if health == "none" and ssh.exec(["docker", "exec", name, "gitlab-ctl", "status"], check=False, timeout=120).ok:
                return time.monotonic() - t0
        sleep(10)
    raise TimeoutError(f"GitLab did not become ready within {timeout}s")


def run_restore_verification(
    *, job_id: str, app: GitLabConfig, rv: RestoreVerificationConfig, prod_ssh_cfg: SSHConfig, prod: SSHClient, host_cfg: SSHConfig, host: SSHClient,
    snapshot_application: dict[str, Any], backup_name: str, artifacts_dir: Path, inventory: dict[str, Any], log: Callable[[str, str], None],
    should_cancel: Callable[[], bool] | None = None, sleep: Callable[[float], None] = time.sleep,
) -> dict[str, Any]:  # fmt: skip
    """Raises RestoreFailed (with the full report) when the restore or a hard validation fails. Always cleans up what it created."""
    name = "bc-restore-" + re.sub(r"[^0-9a-f]", "", job_id)[:12]
    if not _SAFE_NAME.match(name):
        raise ValueError("invalid execution id")
    work = f"{rv.work_dir}/{name}"
    report: dict[str, Any] = {"container": name, "steps": [], "validations": [], "started_at": time.time()}
    t_start = time.monotonic()

    def step(title: str, t0: float) -> None:
        report["steps"].append({"step": title, "seconds": round(time.monotonic() - t0, 1)})
        log("INFO", f"restore verification: {title} ({round(time.monotonic() - t0, 1)}s)")

    def validate(vname: str, ok: bool, detail: str, *, hard: bool = True, performed: bool = True) -> None:
        report["validations"].append({"name": vname, "ok": ok, "detail": detail[:500], "hard": hard, "performed": performed})
        log("INFO" if ok else ("ERROR" if hard else "WARNING"), f"restore verification {vname}: {detail[:200]}")

    try:
        t0 = time.monotonic()
        assert_isolated(prod_ssh_cfg, prod, host_cfg, host)
        image = image_for(app, rv, snapshot_application)
        report["image"] = image
        arts = [artifacts_dir / "gitlab-backup.tar", artifacts_dir / "gitlab-config.tar"]
        missing = [a.name for a in arts if not a.is_file()]
        if missing:
            raise ValueError(f"required artifact(s) missing from the snapshot: {', '.join(missing)} (restore verification needs the configuration archive for gitlab-secrets.json)")
        need = sum(a.stat().st_size for a in arts) * 3 + rv.min_free_gb * 1024**3
        parent = rv.work_dir.rsplit("/", 1)[0] or "/"
        free = int(host.exec_shell(f"mkdir -p -m 700 {shlex.quote(rv.work_dir)} && df -Pk {shlex.quote(rv.work_dir)} | tail -n 1 | awk '{{print $4}}'", timeout=60).stdout.strip() or 0) * 1024
        validate("restore host disk space", free >= need, f"free {free // 1024**2} MiB, need {need // 1024**2} MiB under {rv.work_dir} (parent {parent})")
        if free < need:
            raise RestoreFailed("not enough free space on the restore host", report)
        host.exec_shell(f"umask 077; mkdir -p -- {shlex.quote(work)}", timeout=60)
        step("isolation checks and workspace", t0)

        t0 = time.monotonic()
        rsync.push_files(host_cfg, artifacts_dir, [a.name for a in arts], work, should_cancel=should_cancel, timeout=rv.restore_timeout_seconds)
        step("artifacts transferred to the restore host", t0)

        t0 = time.monotonic()
        if _d(host, "docker", "image", "inspect", image, check=False).returncode != 0:
            if not rv.pull_image:
                raise RestoreFailed(f"image {image} is not present on the restore host and pull_image is false", report)
            _d(host, "docker", "pull", image, timeout=3600)
        for v in ("config", "data", "logs"):
            _d(host, "docker", "volume", "create", f"{name}-{v}")
        secrets = run(["tar", "-xOf", str(arts[1]), "./gitlab-secrets.json"], timeout=60)
        if not secrets.ok:
            secrets = run(["tar", "-xOf", str(arts[1]), "gitlab-secrets.json"], timeout=60)
        if not secrets.ok or not secrets.stdout.strip():
            raise RestoreFailed("gitlab-secrets.json is not in the configuration archive: a restore could not decrypt stored secrets", report)
        _d(host, "docker", "run", "--rm", "-i", "--network", "none", "--entrypoint", "sh", "-v", f"{name}-config:/etc/gitlab", image, "-c",
           "umask 077; cat > /etc/gitlab/gitlab-secrets.json", stdin=secrets.stdout, timeout=600)  # fmt: skip
        del secrets
        step("image and volumes prepared (secrets installed)", t0)

        t0 = time.monotonic()
        _d(host, "docker", "run", "-d", "--name", name, "--network", "none", "--memory", rv.memory, "--cpus", str(rv.cpus), "--shm-size", "256m", "--restart", "no",
           "--hostname", "bc-restore.invalid", "-e", f"GITLAB_OMNIBUS_CONFIG={SANITIZED_OMNIBUS}",
           "-v", f"{name}-config:/etc/gitlab", "-v", f"{name}-data:/var/opt/gitlab", "-v", f"{name}-logs:/var/log/gitlab", image, timeout=600)  # fmt: skip
        wait_ready(host, name, rv.startup_timeout_seconds, should_cancel, sleep)
        step("isolated GitLab started", t0)

        t0 = time.monotonic()
        dest = f"/var/opt/gitlab/backups/{backup_name}_gitlab_backup.tar"
        _d(host, "docker", "cp", f"{work}/gitlab-backup.tar", f"{name}:{dest}", timeout=3600)
        _d(host, "docker", "exec", name, "chown", "git:git", dest)
        _d(host, "docker", "exec", name, "chmod", "600", dest)
        for svc in ("puma", "sidekiq"):
            _d(host, "docker", "exec", name, "gitlab-ctl", "stop", svc, timeout=300)
        res = host.exec(["docker", "exec", "-e", "GITLAB_ASSUME_YES=1", name, "gitlab-backup", "restore", f"BACKUP={backup_name}"], check=False, timeout=rv.restore_timeout_seconds)
        report["restore_output_tail"] = redact(res.tail(1500))
        validate("gitlab-backup restore", res.ok, f"exit {res.returncode}" + ("" if res.ok else f": {redact(res.tail(300))}"))
        if not res.ok:
            raise RestoreFailed("gitlab-backup restore failed", report)
        step("backup restored", t0)

        t0 = time.monotonic()
        _d(host, "docker", "exec", name, "gitlab-ctl", "reconfigure", timeout=3600)
        _d(host, "docker", "exec", name, "gitlab-ctl", "restart", timeout=1800)
        wait_ready(host, name, rv.startup_timeout_seconds, should_cancel, sleep)
        step("reconfigured and restarted", t0)

        t0 = time.monotonic()
        sec = host.exec(["docker", "exec", name, "gitlab-rake", "gitlab:doctor:secrets"], check=False, timeout=1800)
        sec_out = redact(sec.stdout + sec.stderr)
        validate("secrets decrypt (gitlab:doctor:secrets)", sec.ok and not re.search(r"\b(failure|error)s?\b\s*[:=]?\s*[1-9]", sec_out, re.I), f"exit {sec.returncode}: {sec_out[-200:]}")
        cnt = host.exec(["docker", "exec", name, "gitlab-psql", "-d", "gitlabhq_production", "-t", "-A", "-F", "|", "-c", COUNT_SQL], check=False, timeout=300)
        parts = cnt.stdout.strip().split("|") if cnt.ok else []
        if len(parts) == 4 and all(p.isdigit() for p in parts):
            got = dict(zip(("users", "projects", "issues", "merge_requests"), (int(p) for p in parts), strict=True))
            report["restored_counts"] = got
            before, after = (inventory.get("before") or {}).get("counts"), (inventory.get("after") or {}).get("counts")
            if before and after:
                for key, val in got.items():
                    lo, hi = min(before[key], after[key]), max(before[key], after[key])
                    validate(f"restored {key}", lo <= val <= hi, f"restored {val}, production had {lo}..{hi} while the backup ran")
            else:
                validate("restored data amount", True, f"restored {got}; production row counts were not recorded, so the amount could not be compared", hard=False, performed=False)
            validate("restored data is not empty", got["projects"] > 0 or got["users"] > 1, f"{got}")
        else:
            validate("restored row counts", False, "could not read row counts from the restored database")
        paths = [p for p in (inventory.get("after") or inventory.get("before") or {}).get("sample_projects", []) if re.fullmatch(r"[A-Za-z0-9_./-]{1,255}", p)][: rv.sample_projects]
        if paths:
            rr = host.exec(["docker", "exec", "-e", "BC_PATHS=" + ",".join(paths), name, "gitlab-rails", "runner", RUNNER_RUBY], check=False, timeout=1800)
            rows = [ln.split("|") for ln in rr.stdout.splitlines() if ln.count("|") == 3]
            for p, found, exists, commits in rows:
                validate(f"project {p}", found == "true" and exists == "true", f"found={found}, repository exists={exists}, commits={commits}")
            if len(rows) != len(paths):
                validate("sample projects", False, f"{len(rows)} of {len(paths)} sample projects could be checked")
        else:
            validate("sample projects", True, "no sample projects were recorded at backup time", hard=False, performed=False)
        chk = host.exec(["docker", "exec", name, "gitlab-rake", "gitlab:check", "SANITIZE=true"], check=False, timeout=1800)
        validate("gitlab:check", chk.ok, f"exit {chk.returncode} (informational: checks that need a network always fail in isolation)", hard=False)
        step("validations", t0)
        failed = [v for v in report["validations"] if v["hard"] and not v["ok"]]
        report["duration_s"] = round(time.monotonic() - t_start, 1)
        report["passed"] = not failed
        if failed:
            raise RestoreFailed("validation failed: " + "; ".join(f"{v['name']}: {v['detail']}" for v in failed), report)
        return report
    except RestoreFailed:
        report["duration_s"] = round(time.monotonic() - t_start, 1)
        report["passed"] = False
        raise
    except (CommandError, ValueError, TimeoutError, InterruptedError, subprocess.SubprocessError) as e:
        report["duration_s"] = round(time.monotonic() - t_start, 1)
        report["passed"] = False
        if isinstance(e, InterruptedError):
            raise
        raise RestoreFailed(redact(f"{type(e).__name__}: {e}")[:600], report) from e
    finally:
        cleanup(host, name, work, log)


def cleanup(host: SSHClient, name: str, work: str, log: Callable[[str, str], None]) -> None:
    """Remove only the objects this verification created (names are validated); failures are reported, never raised."""
    if not _SAFE_NAME.match(name) or not _SAFE_WORKDIR.match(work):
        log("ERROR", "refusing to clean up unexpected names")
        return
    for argv in (["docker", "rm", "-f", "-v", name], *[["docker", "volume", "rm", "-f", f"{name}-{v}"] for v in ("config", "data", "logs")]):
        try:
            host.exec(argv, check=False, timeout=300)
        except CommandError as e:
            log("WARNING", f"cleanup {' '.join(argv[:3])} failed: {str(e)[:120]}")
    try:
        host.exec_shell(f"rm -rf -- {shlex.quote(work)}", check=False, timeout=300)
    except CommandError as e:
        log("WARNING", f"cleanup of {work} failed: {str(e)[:120]}")

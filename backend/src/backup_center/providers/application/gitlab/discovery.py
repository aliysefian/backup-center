"""Read-only discovery of GitLab containers on a host. Never modifies the host: only `docker ps/inspect/exec cat|test|df|find`."""

from __future__ import annotations

import json
import re
from typing import Any

from ...proc import CommandError
from ...ssh.client import SSHClient
from . import config_scan
from .remote import ARTIFACT_SUFFIX

_IMAGE_RE = re.compile(r"(gitlab/gitlab-(ce|ee)|omnibus-gitlab|gitlab-(ce|ee))", re.IGNORECASE)
_RUNNER_RE = re.compile(r"gitlab-runner", re.IGNORECASE)
DEFAULT_BACKUP_PATH = "/var/opt/gitlab/backups"
VERSION_FILE = "/opt/gitlab/embedded/service/gitlab-rails/VERSION"
EE_DIR = "/opt/gitlab/embedded/service/gitlab-rails/ee"


def _in(ssh: SSHClient, container: str, *cmd: str, timeout: float = 60) -> tuple[bool, str]:
    r = ssh.exec(["docker", "exec", container, *cmd], timeout=timeout, check=False)
    return r.ok, r.stdout


def list_gitlab_containers(ssh: SSHClient) -> tuple[list[dict[str, str]], list[str]]:
    """(gitlab containers, runner container names) from `docker ps -a`."""
    res = ssh.exec(["docker", "ps", "-a", "--no-trunc", "--format", "{{.ID}}|{{.Names}}|{{.Image}}|{{.State}}"], timeout=60)
    gl: list[dict[str, str]] = []
    runners: list[str] = []
    for line in res.stdout.splitlines():
        parts = line.split("|", 3)
        if len(parts) != 4:
            continue
        cid, name, image, state = parts
        if _RUNNER_RE.search(image):
            runners.append(name)
        elif _IMAGE_RE.search(image):
            gl.append({"id": cid, "name": name, "image": image, "state": state})
    return gl, runners


def inspect_installation(ssh: SSHClient, c: dict[str, str], runners: list[str]) -> dict[str, Any]:
    incomplete: list[str] = []
    raw = json.loads(ssh.exec(["docker", "inspect", "--type", "container", c["id"]], timeout=60).stdout)[0]
    labels = (raw.get("Config") or {}).get("Labels") or {}
    state = raw.get("State") or {}
    running = bool(state.get("Running"))
    mounts = [{"type": m.get("Type"), "source": m.get("Source"), "destination": m.get("Destination"), "name": m.get("Name")} for m in raw.get("Mounts") or []]
    compose = None
    if labels.get("com.docker.compose.project"):
        cfgfiles = [f for f in str(labels.get("com.docker.compose.project.config_files", "")).split(",") if f]
        compose = {
            "project": labels.get("com.docker.compose.project"), "service": labels.get("com.docker.compose.service"),
            "working_dir": labels.get("com.docker.compose.project.working_dir"), "config_files": cfgfiles,
        }
    image = (raw.get("Config") or {}).get("Image") or c["image"]
    edition = "CE" if re.search(r"gitlab-ce|-ce\b", image, re.IGNORECASE) else "EE" if re.search(r"gitlab-ee|-ee\b", image, re.IGNORECASE) else "unknown"
    version: str | None = None
    backup_path, backup_path_source = DEFAULT_BACKUP_PATH, "default"
    settings: dict[str, Any] = {}
    disk: dict[str, Any] = {}
    existing: list[dict[str, Any]] = []
    # settings from the container environment (GITLAB_OMNIBUS_CONFIG): parsed, never stored or logged as text
    for env in (raw.get("Config") or {}).get("Env") or []:
        if env.startswith("GITLAB_OMNIBUS_CONFIG="):
            settings.update(config_scan.parse_settings(env.split("=", 1)[1]))
    if running:
        try:
            ok, out = _in(ssh, c["id"], "cat", VERSION_FILE)
            if ok and out.strip():
                version = out.strip().split("-")[0]
            else:
                incomplete.append("version")
            if edition == "unknown":
                edition = "EE" if _in(ssh, c["id"], "test", "-d", EE_DIR)[0] else "CE"
            ok, rb = _in(ssh, c["id"], "cat", "/etc/gitlab/gitlab.rb")
            if ok:
                settings.update({k: v for k, v in config_scan.parse_settings(rb).items()})
            else:
                incomplete.append("gitlab.rb")
            configured = settings.get("gitlab_rails['backup_path']")
            if configured and str(configured).startswith("/"):
                backup_path, backup_path_source = str(configured).rstrip("/"), "gitlab.rb"
            ok, out = _in(ssh, c["id"], "df", "-Pk", backup_path)
            lines = out.strip().splitlines()
            if ok and len(lines) >= 2:
                f = lines[-1].split()
                disk = {"total_bytes": int(f[1]) * 1024, "free_bytes": int(f[3]) * 1024, "mount": f[-1]}
            else:
                incomplete.append("disk space")
            ok, out = _in(ssh, c["id"], "find", backup_path, "-maxdepth", "1", "-name", f"*{ARTIFACT_SUFFIX}", "-printf", "%f|%s|%T@\\n")
            if ok:
                for ln in out.splitlines():
                    n, _, rest = ln.partition("|")
                    size, _, mt = rest.partition("|")
                    if size.isdigit():
                        existing.append({"name": n, "size": int(size), "mtime": float(mt) if mt.replace(".", "", 1).isdigit() else None})
        except CommandError as e:
            incomplete.append(f"container commands failed: {str(e)[:120]}")
    else:
        incomplete.append("container is not running: version, backup path and disk space could not be read")
    deps = config_scan.external_dependencies(settings, [], runners)
    suggested: dict[str, Any] = {"type": "gitlab", "backup_path": backup_path}
    if compose and compose["config_files"] and compose["service"]:
        suggested.update(deployment="docker-compose", compose_file=compose["config_files"][0], compose_service=compose["service"], compose_project=compose["project"])
        if compose["working_dir"]:
            suggested["compose_project_directory"] = compose["working_dir"]
    else:
        suggested.update(deployment="docker", container=c["name"])
    return {
        "container": c["name"], "container_id": c["id"][:12], "image": image, "edition": edition, "version": version,
        "state": state.get("Status"), "health": (state.get("Health") or {}).get("Status"),
        "deployment_type": "docker-compose" if compose else "docker", "compose": compose, "mounts": mounts,
        "backup_path": backup_path, "backup_path_source": backup_path_source, "config_path": "/etc/gitlab", "disk": disk, "existing_backups": existing[:50],
        "settings": {k: v for k, v in settings.items() if k != "gitlab_rails['backup_upload_connection']"}, "external_dependencies": deps, "runners_detected": runners,
        "suggested_config": suggested, "incomplete": incomplete,
    }


def discover(ssh: SSHClient, hint: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    gl, runners = list_gitlab_containers(ssh)
    return [inspect_installation(ssh, c, runners) for c in gl]

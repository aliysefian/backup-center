"""Setup helpers of the Read-only Backup Export wizard: per-server key pair, authorized_keys line, and a PROPOSED toolkit configuration.

Backup Center never writes to the production server: everything here is text for a production administrator to review and install by hand.
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path
from typing import Any

import yaml

from ..providers.proc import run

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}\Z")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}\Z")
DBNAME_BAD = re.compile(r"[\x00-\x1f\x7f]")
FORBIDDEN = ("/etc/shadow", "/etc/gshadow", "/root", "/proc", "/sys", "/dev", "/run/docker.sock", "/var/run/docker.sock")


class SetupError(ValueError):
    pass


def generate_keypair(server_id: str) -> tuple[str, str, str]:
    """A fresh Ed25519 key pair for ONE server (never shared between servers). Returns (private, public, fingerprint)."""
    with tempfile.TemporaryDirectory(prefix="bc-key-") as d:
        key = Path(d) / "k"
        r = run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", f"backup-center:{server_id}", "-f", str(key)], timeout=30)
        if not r.ok:
            raise SetupError("ssh-keygen failed: " + r.tail(200))
        priv, pub = key.read_text(), key.with_suffix(".pub").read_text().strip()
        return priv, pub, fingerprint(pub)


def fingerprint(public_key: str) -> str:
    r = run(["ssh-keygen", "-lf", "-"], input_data=public_key + "\n", timeout=15)
    if not r.ok or not r.stdout.split()[1:2]:
        raise SetupError("not a valid OpenSSH public key")
    return r.stdout.split()[1]


def public_from_private(private_path: str) -> str:
    r = run(["ssh-keygen", "-y", "-f", private_path], timeout=15)
    if not r.ok:
        raise SetupError("cannot derive the public key")
    return r.stdout.strip()


def authorized_keys_line(public_key: str, from_address: str | None = None) -> str:
    if from_address:
        if not re.match(r"^[0-9a-fA-F:.,/*!?]+$", from_address):
            raise SetupError("invalid address restriction")
        return f'from="{from_address}",restrict {public_key}'
    return f"restrict {public_key}"


def _check_source_id(i: Any) -> str:
    if not isinstance(i, str) or not ID_RE.match(i):
        raise SetupError(f"invalid source id {i!r}: lower-case letters, digits, - and _")
    return i


def render_config(server_id: str, *, postgresql: list[dict[str, Any]] | None = None, gitlab: list[dict[str, Any]] | None = None, files: list[dict[str, Any]] | None = None) -> str:
    """A reviewable /etc/backup-export/config.yaml. Databases are always explicit; nothing is included automatically; credentials are only REFERENCED by file name."""
    if not ID_RE.match(server_id):
        raise SetupError("invalid server id")
    seen: set[str] = set()
    cfg: dict[str, Any] = {"version": 1, "server_id": server_id}
    pgs = []
    for p in postgresql or []:
        pid = _check_source_id(p.get("id"))
        dbs = p.get("databases")
        if not isinstance(dbs, list) or not dbs or any((not isinstance(x, str)) or not x or len(x) > 63 or DBNAME_BAD.search(x) for x in dbs):
            raise SetupError(f"{pid}: list the databases explicitly (non-empty names, no control characters)")
        item: dict[str, Any] = {"id": pid, "enabled": bool(p.get("enabled", True)), "username": p.get("username") or "backup_user", "databases": dbs, "globals_backup": bool(p.get("globals_backup", True))}
        if p.get("deployment", "docker-compose") == "docker":
            if not NAME_RE.match(str(p.get("container", ""))):
                raise SetupError(f"{pid}: container name required")
            item |= {"deployment": "docker", "container": p["container"]}
        else:
            if not NAME_RE.match(str(p.get("project", ""))) or not NAME_RE.match(str(p.get("service", ""))):
                raise SetupError(f"{pid}: Compose project and service required")
            item |= {"deployment": "docker-compose", "project": p["project"], "service": p["service"]}
        if p.get("credential_ref"):
            if not NAME_RE.match(str(p["credential_ref"])):
                raise SetupError(f"{pid}: credential_ref must be a plain file name")
            item["credential_ref"] = p["credential_ref"]
        item["schedule"] = {"on_calendar": p.get("on_calendar", "*-*-* 00/6:00:00"), "expected_interval_hours": int(p.get("expected_interval_hours", 6))}
        pgs.append(item)
        seen.add(pid)
    gls = []
    for g in gitlab or []:
        gid = _check_source_id(g.get("id"))
        if not NAME_RE.match(str(g.get("project", ""))) or not NAME_RE.match(str(g.get("service", ""))):
            raise SetupError(f"{gid}: Compose project and service required")
        gls.append({"id": gid, "enabled": bool(g.get("enabled", True)), "deployment": "docker-compose", "project": g["project"], "service": g["service"], "config_files": [x for x in (g.get("config_files") or ["/etc/gitlab/gitlab.rb"]) if isinstance(x, str) and x.startswith("/") and ".." not in x.split("/")], "include_secrets": bool(g.get("include_secrets", False))})
    fls = []
    for f in files or []:
        fid = _check_source_id(f.get("id"))
        path = str(f.get("path", ""))
        if not path.startswith("/") or ".." in path.split("/") or any(path == x or path.startswith(x + "/") for x in FORBIDDEN) or path.count("/") < 2:
            raise SetupError(f"{fid}: {path!r} is not an allowed backup source (an absolute path of the application's own files; system secrets and the Docker socket are refused)")
        fls.append({"id": fid, "enabled": bool(f.get("enabled", True)), "path": path, **({"sensitive": True} if f.get("sensitive") else {})})
    if pgs:
        cfg["postgresql"] = {"instances": pgs}
    if gls:
        cfg["gitlab"] = {"instances": gls}
    if fls:
        cfg["files"] = {"sources": fls}
    cfg["retention"] = {"minimum_age_hours": 72, "keep_last_successful": 3}
    cfg["limits"] = {"max_concurrent_backups": 1, "min_free_disk_percent": 20, "max_execution_minutes": 180}
    ids = [x["id"] for x in [*pgs, *gls, *fls]]
    if len(set(ids)) != len(ids):
        raise SetupError("duplicate source ids")
    header = ("# PROPOSED by Backup Center: review every line, then save as /etc/backup-export/config.yaml (root:root 0600) on the production server.\n"
              "# Backup Center never writes this file. Put database passwords in /etc/backup-export/credentials/<credential_ref> (root, 0600), never in this file.\n")
    return header + yaml.safe_dump(cfg, sort_keys=False, default_flow_style=False)


def install_steps(server_id: str, host: str, public_key: str, fp: str, release_url: str = "https://github.com/aliysefian/backup-center/releases") -> list[dict[str, Any]]:
    return [
        {"title": "Get and verify the toolkit", "commands": ["# build it on a trusted machine: git clone the repository, then: bash tools/backup-export/release.sh dist   (or download a published release from " + release_url + ")", "sha256sum -c backup-export-<version>.tar.gz.sha256", "tar xzf backup-export-<version>.tar.gz && cd backup-export-<version>"]},
        {"title": "Install it (as a production administrator)", "commands": ["echo '" + authorized_keys_line(public_key).split(" ", 1)[1] + "' > /tmp/backup-center.pub", "sudo ./install.sh --pubkey-file /tmp/backup-center.pub --from-ip <BACKUP_CENTER_IP>"], "note": f"The key fingerprint is {fp}. Nothing is scheduled by the installer."},
        {"title": "Review the configuration", "commands": ["sudo editor /etc/backup-export/config.yaml", "sudo backup-export validate-config"], "note": "Use the proposed configuration from this wizard as a starting point."},
        {"title": "Run one export by hand", "commands": ["sudo backup-export run --source <source-id>", "sudo backup-export list"]},
        {"title": "Schedule it", "commands": ["sudo backup-export render-systemd && sudo systemctl daemon-reload", "sudo systemctl enable --now backup-export-<source-id>.timer backup-export-retention.timer backup-export-status.timer"]},
        {"title": "Verify the security controls on the server", "commands": ["sudo backup-export doctor"], "note": "A successful SFTP login proves none of these controls; the doctor checks them on the host."},
        {"title": "Give Backup Center the host key fingerprint", "commands": [f"ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub   # compare with the fingerprint Backup Center shows for {host}"]},
    ]

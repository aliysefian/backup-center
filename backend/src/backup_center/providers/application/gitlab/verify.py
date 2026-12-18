"""Structural verification of GitLab backup archives. Nothing is ever extracted to disk: members are listed (`tar -tf`) and a
single small member is streamed to memory (`tar -xOf`), so a malicious archive cannot write outside anything."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from ...proc import run
from ..base import VerificationReport

# SKIP token -> (member that must exist when the component is not skipped, is it fatal when missing)
COMPONENT_MEMBERS: dict[str, tuple[str, bool]] = {
    "db": ("db/database.sql.gz", True), "repositories": ("repositories", False), "uploads": ("uploads.tar.gz", False),
    "builds": ("builds.tar.gz", False), "artifacts": ("artifacts.tar.gz", False), "lfs": ("lfs.tar.gz", False),
    "terraform_state": ("terraform_state.tar.gz", False), "registry": ("registry.tar.gz", False), "pages": ("pages.tar.gz", False),
    "packages": ("packages.tar.gz", False), "ci_secure_files": ("ci_secure_files.tar.gz", False), "external_diffs": ("external_diffs.tar.gz", False),
}
MAX_MEMBER_BYTES = 256 * 1024


def list_members(path: Path, should_cancel: Callable[[], bool] | None = None, *, timeout: float = 6 * 3600) -> tuple[set[str], list[str], int]:
    """(top-level names, unsafe member names, entry count). Raises ValueError if tar cannot read the archive."""
    top: set[str] = set()
    unsafe: list[str] = []
    n = 0

    def on_line(stream: str, line: str) -> None:
        nonlocal n
        if stream != "stdout":
            return
        n += 1
        name = line.strip()
        parts = [p for p in name.split("/") if p not in ("", ".")]
        if name.startswith("/") or ".." in parts:
            if len(unsafe) < 20:
                unsafe.append(name[:200])
        if len(parts) == 1:
            top.add(parts[0] + ("/" if name.endswith("/") else ""))
        elif parts:
            top.add(parts[0] + "/")
            top.add(parts[0] + "/" + parts[1] + ("/" if len(parts) > 2 or name.endswith("/") else ""))

    res = run(["tar", "-tf", str(path)], timeout=timeout, should_cancel=should_cancel, on_line=on_line, capture_stdout=False)
    if not res.ok:
        raise ValueError(f"tar cannot read the archive: {res.tail(400)}")
    return top, unsafe, n


def read_member(path: Path, member: str, should_cancel: Callable[[], bool] | None = None) -> str | None:
    """One small member streamed to memory (never to disk). Archives written with `tar -C dir .` name it `./<member>`."""
    for name in (member, "./" + member):
        res = run(["tar", "-xOf", str(path), "--", name], timeout=300, should_cancel=should_cancel)
        if res.ok and len(res.stdout) <= MAX_MEMBER_BYTES:
            return res.stdout
    return None


def _has(top: set[str], member: str) -> bool:
    m = member.rstrip("/")
    return m in top or (m + "/") in top


def parse_backup_information(text: str | None) -> dict[str, Any]:
    if not text:
        return {}
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return {}
    if not isinstance(data, dict):
        return {}
    clean = {str(k).lstrip(":"): v for k, v in data.items()}
    skipped = clean.get("skipped")
    if isinstance(skipped, str):
        skipped = [x for x in re.split(r"[,\s]+", skipped) if x]
    return {
        "gitlab_version": str(clean["gitlab_version"]) if clean.get("gitlab_version") is not None else None,
        "backup_created_at": str(clean["backup_created_at"]) if clean.get("backup_created_at") is not None else None,
        "skipped": skipped if isinstance(skipped, list) else [],
        "installation_type": str(clean["installation_type"]) if clean.get("installation_type") is not None else None,
        "backup_id": str(clean["backup_id"]) if clean.get("backup_id") is not None else None,
    }


def verify_application_archive(path: Path, skip: list[str], expected_version: str | None, should_cancel: Callable[[], bool] | None = None) -> VerificationReport:
    rep = VerificationReport(structure_ok=True)
    try:
        top, unsafe, n = list_members(path, should_cancel)
    except ValueError as e:
        rep.structure_ok = False
        rep.failures.append(str(e))
        rep.checks.append({"name": "archive readable", "ok": False, "detail": str(e)})
        return rep
    rep.checks.append({"name": "archive readable", "ok": True, "detail": f"{n} entries"})
    if unsafe:
        rep.structure_ok = False
        rep.failures.append(f"archive contains unsafe member names (absolute or '..'): {unsafe[:3]}")
    rep.checks.append({"name": "member names safe", "ok": not unsafe, "detail": "" if not unsafe else str(unsafe[:3])})
    info_ok = _has(top, "backup_information.yml")
    rep.checks.append({"name": "backup_information.yml present", "ok": info_ok, "detail": ""})
    if not info_ok:
        rep.structure_ok = False
        rep.failures.append("backup_information.yml is missing: this is not a complete GitLab backup archive")
        return rep
    info = parse_backup_information(read_member(path, "backup_information.yml", should_cancel))
    rep.facts["backup_information"] = info
    if not info.get("gitlab_version"):
        rep.checks.append({"name": "gitlab_version recorded", "ok": False, "detail": "backup_information.yml has no gitlab_version"})
        rep.failures.append("backup_information.yml has no gitlab_version")
        rep.structure_ok = False
    else:
        rep.checks.append({"name": "gitlab_version recorded", "ok": True, "detail": info["gitlab_version"]})
        if expected_version and info["gitlab_version"].split("-")[0] != expected_version.split("-")[0]:
            rep.checks.append({"name": "version matches discovery", "ok": False, "detail": f"archive {info['gitlab_version']} vs running {expected_version}"})
            rep.facts["version_mismatch"] = True
    archive_skipped = set(info.get("skipped") or [])
    effective_skip = set(skip) | archive_skipped
    for token, (member, fatal) in COMPONENT_MEMBERS.items():
        if token in effective_skip:
            continue
        present = _has(top, member)
        rep.checks.append({"name": f"component {token}", "ok": present, "detail": member})
        if not present:
            if fatal:
                rep.structure_ok = False
                rep.failures.append(f"required component {token} ({member}) is missing from the archive")
            else:
                rep.facts.setdefault("missing_components", []).append(token)
    if set(skip) - archive_skipped:
        rep.facts["skip_not_recorded"] = sorted(set(skip) - archive_skipped)
    return rep


def verify_config_archive(path: Path, should_cancel: Callable[[], bool] | None = None) -> tuple[VerificationReport, dict[str, bool]]:
    """Coverage of the configuration archive: names only, never contents."""
    rep = VerificationReport(structure_ok=True)
    cov = {"gitlab.rb": False, "gitlab-secrets.json": False, "ssl": False, "trusted-certs": False, "ssh_host_keys": False}
    try:
        top, unsafe, n = list_members(path, should_cancel, timeout=600)
    except ValueError as e:
        rep.structure_ok = False
        rep.failures.append(str(e))
        return rep, cov
    if unsafe:
        rep.structure_ok = False
        rep.failures.append(f"configuration archive has unsafe member names: {unsafe[:3]}")
    cov["gitlab.rb"] = _has(top, "gitlab.rb")
    cov["gitlab-secrets.json"] = _has(top, "gitlab-secrets.json")
    cov["ssl"] = any(t.startswith("ssl/") and t != "ssl/" for t in top)
    cov["trusted-certs"] = any(t.startswith("trusted-certs/") and t != "trusted-certs/" for t in top)
    cov["ssh_host_keys"] = any(re.match(r"^ssh_host_\w+_key", t) for t in top)
    rep.checks.append({"name": "configuration archive readable", "ok": True, "detail": f"{n} entries"})
    return rep, cov

"""Strict, versioned local configuration. Unknown keys are errors; every path and identifier is validated."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,62}\Z")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}\Z")
CRED_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}\Z")
CTRL = re.compile(r"[\x00-\x1f\x7f]")


class ConfigError(ValueError):
    pass


def _only(d: dict[str, Any], allowed: set[str], where: str) -> None:
    extra = set(d) - allowed
    if extra:
        raise ConfigError(f"{where}: unknown key(s) {sorted(extra)}")


def _id(v: Any, where: str) -> str:
    if not isinstance(v, str) or not ID_RE.match(v):
        raise ConfigError(f"{where}: must match {ID_RE.pattern}")
    return v


def _abs(v: Any, where: str) -> str:
    if not isinstance(v, str) or not v.startswith("/") or CTRL.search(v) or ".." in v.split("/"):
        raise ConfigError(f"{where}: must be an absolute path without '..' or control characters")
    return v.rstrip("/") or "/"


def _int(v: Any, where: str, lo: int, hi: int) -> int:
    if isinstance(v, bool) or not isinstance(v, int) or not lo <= v <= hi:
        raise ConfigError(f"{where}: integer {lo}..{hi} expected")
    return v


@dataclass
class Container:
    deployment: str  # docker | docker-compose
    container: str | None = None  # docker
    project: str | None = None  # docker-compose
    service: str | None = None
    working_directory: str | None = None


def _container(d: dict[str, Any], where: str) -> Container:
    dep = d.get("deployment")
    if dep == "docker":
        c = d.get("container")
        if not isinstance(c, str) or not NAME_RE.match(c):
            raise ConfigError(f"{where}.container: container name expected")
        return Container("docker", container=c)
    if dep == "docker-compose":
        p, s = d.get("project"), d.get("service")
        if not isinstance(p, str) or not NAME_RE.match(p) or not isinstance(s, str) or not NAME_RE.match(s):
            raise ConfigError(f"{where}: docker-compose needs a valid project and service")
        wd = _abs(d["working_directory"], f"{where}.working_directory") if d.get("working_directory") else None
        return Container("docker-compose", project=p, service=s, working_directory=wd)
    raise ConfigError(f"{where}.deployment: 'docker' or 'docker-compose'")


@dataclass
class Schedule:
    on_calendar: str = "*-*-* 02:30:00"
    jitter_seconds: int = 300
    expected_interval_hours: int = 24  # how often an export is expected: lets Backup Center call a source overdue


def _schedule(d: Any, where: str) -> Schedule:
    if d is None:
        return Schedule()
    if not isinstance(d, dict):
        raise ConfigError(f"{where}: mapping expected")
    _only(d, {"on_calendar", "jitter_seconds", "expected_interval_hours"}, where)
    oc = d.get("on_calendar", "*-*-* 02:30:00")
    if not isinstance(oc, str) or CTRL.search(oc) or not re.match(r"^[A-Za-z0-9 :*,./-]{1,80}\Z", oc):
        raise ConfigError(f"{where}.on_calendar: a systemd OnCalendar expression (letters, digits, space and : * , . / -)")
    return Schedule(oc, _int(d.get("jitter_seconds", 300), f"{where}.jitter_seconds", 0, 3600), _int(d.get("expected_interval_hours", 24), f"{where}.expected_interval_hours", 1, 24 * 90))


@dataclass
class PgInstance:
    id: str
    enabled: bool
    target: Container
    databases: list[str]
    username: str
    port: int
    host: str | None
    globals_backup: bool
    globals_role_passwords: bool
    credential_ref: str | None
    schedule: Schedule
    compression: int = 6


@dataclass
class GitlabInstance:
    id: str
    enabled: bool
    target: Container
    config_files: list[str]
    include_secrets: bool
    schedule: Schedule
    skip: list[str] = field(default_factory=list)
    backup_path: str = "/var/opt/gitlab/backups"  # gitlab_rails['backup_path'] INSIDE the container


@dataclass
class FileSource:
    id: str
    path: str
    sensitive: bool
    schedule: Schedule
    excludes: list[str] = field(default_factory=list)
    enabled: bool = True


@dataclass
class Retention:
    minimum_age_hours: int = 72
    keep_last_successful: int = 3
    max_export_bytes: int | None = None


@dataclass
class Limits:
    max_concurrent_backups: int = 1
    min_free_disk_percent: int = 20
    max_staging_bytes: int = 107374182400
    max_execution_minutes: int = 180


@dataclass
class Encryption:
    enabled: bool = False
    age_recipients: list[str] = field(default_factory=list)


@dataclass
class Config:
    server_id: str
    export_dir: Path
    staging_dir: Path
    state_dir: Path
    credentials_dir: Path
    postgresql: list[PgInstance]
    gitlab: list[GitlabInstance]
    files: list[FileSource]
    retention: Retention
    limits: Limits
    encryption: Encryption
    source_retention: dict[str, Retention]

    def source_ids(self) -> list[str]:
        return [*(p.id for p in self.postgresql), *(g.id for g in self.gitlab), *(f.id for f in self.files)]


FORBIDDEN_FILE_PREFIXES = ("/etc/shadow", "/etc/gshadow", "/root", "/proc", "/sys", "/dev", "/var/run/docker.sock", "/run/docker.sock")
FORBIDDEN_FILE_FRAGMENTS = (".ssh/", "id_rsa", "id_ed25519", "id_ecdsa", ".docker/config.json")


def _file_path(v: Any, where: str) -> str:
    p = _abs(v, where)
    if p == "/" or any(p == f or p.startswith(f.rstrip("/") + "/") for f in FORBIDDEN_FILE_PREFIXES) or any(x in p + "/" for x in FORBIDDEN_FILE_FRAGMENTS):
        raise ConfigError(f"{where}: {p} is not an allowed backup source (system secrets, SSH keys and Docker credentials are never collected)")
    if p.count("/") < 2:
        raise ConfigError(f"{where}: {p} is too broad; list the application's own directory or file")
    return p


def parse(raw: dict[str, Any]) -> Config:
    if not isinstance(raw, dict):
        raise ConfigError("the configuration must be a mapping")
    _only(raw, {"version", "server_id", "export", "postgresql", "gitlab", "files", "retention", "limits", "encryption"}, "config")
    if raw.get("version") != 1:
        raise ConfigError("version: 1 expected")
    export = raw.get("export") or {}
    _only(export, {"directory", "staging_directory", "state_directory", "credentials_directory"}, "export")
    cfg_dirs = {
        "export_dir": Path(_abs(export.get("directory", "/var/lib/backup-export/sftp-root/exports"), "export.directory")),
        "staging_dir": Path(_abs(export.get("staging_directory", "/var/lib/backup-export/private-staging"), "export.staging_directory")),
        "state_dir": Path(_abs(export.get("state_directory", "/var/lib/backup-export/state"), "export.state_directory")),
        "credentials_dir": Path(_abs(export.get("credentials_directory", "/etc/backup-export/credentials"), "export.credentials_directory")),
    }
    if str(cfg_dirs["staging_dir"]).startswith(str(cfg_dirs["export_dir"])) or str(cfg_dirs["export_dir"]).startswith(str(cfg_dirs["staging_dir"])):
        raise ConfigError("export.staging_directory must not be inside the export directory (or the reverse)")
    pgs, gls, fls, seen = [], [], [], set()

    def uniq(i: str) -> str:
        if i in seen:
            raise ConfigError(f"duplicate source id {i!r}")
        seen.add(i)
        return i

    src_ret: dict[str, Retention] = {}
    for n, p in enumerate((raw.get("postgresql") or {}).get("instances", []) if isinstance(raw.get("postgresql") or {}, dict) else []):
        w = f"postgresql.instances[{n}]"
        _only(p, {"id", "enabled", "deployment", "container", "project", "service", "working_directory", "databases", "username", "port", "host", "globals_backup", "globals_role_passwords", "credential_ref", "schedule", "compression", "retention"}, w)
        dbs = p.get("databases")
        if not isinstance(dbs, list) or not dbs or any((not isinstance(x, str)) or not x or len(x) > 63 or CTRL.search(x) for x in dbs):
            raise ConfigError(f"{w}.databases: an explicit, non-empty list of database names (no wildcards, no automatic inclusion)")
        ref = p.get("credential_ref")
        if ref is not None and (not isinstance(ref, str) or not CRED_RE.match(ref)):
            raise ConfigError(f"{w}.credential_ref: a file name inside the credentials directory")
        user = p.get("username", "postgres")
        if not isinstance(user, str) or not re.match(r"^[A-Za-z_][A-Za-z0-9_$.-]{0,62}\Z", user):
            raise ConfigError(f"{w}.username: invalid role name")
        host = p.get("host")
        if host is not None and (not isinstance(host, str) or not re.match(r"^[A-Za-z0-9._:-]{1,253}\Z", host) or host.startswith("-")):
            raise ConfigError(f"{w}.host: invalid host")
        pid = uniq(_id(p.get("id"), f"{w}.id"))
        if "retention" in p:
            src_ret[pid] = _retention(p["retention"], f"{w}.retention")
        pgs.append(PgInstance(pid, bool(p.get("enabled", True)), _container(p, w), list(dbs), user, _int(p.get("port", 5432), f"{w}.port", 1, 65535), host,
                              bool(p.get("globals_backup", False)), bool(p.get("globals_role_passwords", False)), ref, _schedule(p.get("schedule"), f"{w}.schedule"), _int(p.get("compression", 6), f"{w}.compression", 0, 9)))  # fmt: skip
    for n, g in enumerate((raw.get("gitlab") or {}).get("instances", []) if isinstance(raw.get("gitlab") or {}, dict) else []):
        w = f"gitlab.instances[{n}]"
        _only(g, {"id", "enabled", "deployment", "container", "project", "service", "working_directory", "config_files", "include_secrets", "schedule", "skip", "retention", "backup_path"}, w)
        gid = uniq(_id(g.get("id"), f"{w}.id"))
        if "retention" in g:
            src_ret[gid] = _retention(g["retention"], f"{w}.retention")
        gls.append(GitlabInstance(gid, bool(g.get("enabled", True)), _container(g, w), [_file_path(x, f"{w}.config_files") for x in g.get("config_files", [])], bool(g.get("include_secrets", False)), _schedule(g.get("schedule"), f"{w}.schedule"), [str(x) for x in g.get("skip", []) if re.match(r"^[a-z_]{1,32}\Z", str(x))], _abs(g.get("backup_path", "/var/opt/gitlab/backups"), f"{w}.backup_path")))  # fmt: skip
    for n, f in enumerate((raw.get("files") or {}).get("sources", []) if isinstance(raw.get("files") or {}, dict) else []):
        w = f"files.sources[{n}]"
        _only(f, {"id", "enabled", "path", "sensitive", "schedule", "excludes", "retention"}, w)
        fid = uniq(_id(f.get("id"), f"{w}.id"))
        if "retention" in f:
            src_ret[fid] = _retention(f["retention"], f"{w}.retention")
        ex = f.get("excludes", [])
        if not isinstance(ex, list) or any((not isinstance(x, str)) or CTRL.search(x) or x.startswith("/") or ".." in x.split("/") for x in ex):
            raise ConfigError(f"{w}.excludes: relative patterns without '..'")
        fls.append(FileSource(fid, _file_path(f.get("path"), f"{w}.path"), bool(f.get("sensitive", False)), _schedule(f.get("schedule"), f"{w}.schedule"), list(ex), bool(f.get("enabled", True))))
    enc = raw.get("encryption") or {}
    _only(enc, {"enabled", "age_recipients"}, "encryption")
    rec = list(enc.get("age_recipients", []))
    if enc.get("enabled") and (not rec or any((not isinstance(r, str)) or not re.match(r"^age1[a-z0-9]{50,}\Z", r) for r in rec)):
        raise ConfigError("encryption.age_recipients: at least one age public key (age1...) when encryption is enabled; never a private key")
    return Config(_id(raw.get("server_id"), "server_id"), cfg_dirs["export_dir"], cfg_dirs["staging_dir"], cfg_dirs["state_dir"], cfg_dirs["credentials_dir"], pgs, gls, fls,
                  _retention(raw.get("retention") or {}, "retention"), _limits(raw.get("limits") or {}), Encryption(bool(enc.get("enabled", False)), rec), src_ret)  # fmt: skip


def _retention(d: Any, where: str) -> Retention:
    _only(d, {"minimum_age_hours", "keep_last_successful", "max_export_bytes"}, where)
    mx = d.get("max_export_bytes")
    return Retention(_int(d.get("minimum_age_hours", 72), f"{where}.minimum_age_hours", 0, 24 * 3650), _int(d.get("keep_last_successful", 3), f"{where}.keep_last_successful", 1, 1000), None if mx is None else _int(mx, f"{where}.max_export_bytes", 1, 1 << 60))  # fmt: skip


def _limits(d: Any) -> Limits:
    _only(d, {"max_concurrent_backups", "min_free_disk_percent", "max_staging_bytes", "max_execution_minutes"}, "limits")
    return Limits(_int(d.get("max_concurrent_backups", 1), "limits.max_concurrent_backups", 1, 8), _int(d.get("min_free_disk_percent", 20), "limits.min_free_disk_percent", 1, 90), _int(d.get("max_staging_bytes", 107374182400), "limits.max_staging_bytes", 1 << 20, 1 << 60), _int(d.get("max_execution_minutes", 180), "limits.max_execution_minutes", 1, 1440))  # fmt: skip


def load(path: str | Path) -> Config:
    p = Path(path)
    try:
        raw = yaml.safe_load(p.read_text())
    except yaml.YAMLError as e:
        raise ConfigError(f"{p}: invalid YAML: {e}") from e
    return parse(raw)

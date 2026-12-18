"""Preflight / connection test: SSH auth + host identity, database access, remote paths, required tools."""

from __future__ import annotations

import shutil
from dataclasses import asdict, dataclass
from pathlib import Path

from ..core.config import Settings, SourceConfig
from ..providers.docker.remote import RemoteDocker
from ..providers.postgresql.remote import RemotePostgres
from ..providers.proc import CommandError
from ..providers.ssh.client import SSHClient
from ..storage.layout import StorageError, check_storage


@dataclass
class Check:
    name: str
    ok: bool
    detail: str = ""
    severity: str = "error"  # error | warning

    def as_dict(self) -> dict:
        return asdict(self)


def read_password(cfg: SourceConfig) -> str | None:
    pg = cfg.postgresql
    if pg and pg.password_file:
        return Path(pg.password_file).read_text().strip()
    return None


def local_checks(s: Settings, *, need_bytes: int = 0, restore: bool = True) -> list[Check]:
    out: list[Check] = []
    try:
        info = check_storage(s, need_bytes=need_bytes)
        out.append(Check("storage", True, f"free {info['free'] // 1024**2} MiB of {info['total'] // 1024**2} MiB"))
    except StorageError as e:
        out.append(Check("storage", False, str(e)))
    for tool in ("ssh", "rsync", *(["restic"] if s.storage_mode == "restic" else [])):
        out.append(Check(f"local tool: {tool}", shutil.which(tool) is not None, shutil.which(tool) or "not found"))
    if s.storage_mode == "restic":
        out.append(Check("restic password file", s.restic_password_file.exists(), str(s.restic_password_file)))
    out.append(Check("manifest signing key", s.signing_key_file.exists(), str(s.signing_key_file)))
    if restore and s.restore_test_enabled:
        from ..recovery.restore_test import restore_db_ready

        ok, detail = restore_db_ready(s)
        out.append(Check("restore-db reachable", ok, detail))
    return out


def source_checks(cfg: SourceConfig, ssh: SSHClient) -> list[Check]:
    out: list[Check] = []
    c = cfg.ssh
    for label, p in (("ssh private key", c.private_key_path), ("known_hosts", c.known_hosts_path)):
        out.append(Check(label, Path(p).is_file(), p if Path(p).is_file() else f"missing: {p}"))
    if not all(x.ok for x in out):
        return out
    try:
        ssh.check_connection()
        out.append(Check("ssh authentication + host key", True, f"{c.username}@{c.host}:{c.port} (host key matched known_hosts)"))
    except CommandError as e:
        out.append(Check("ssh authentication + host key", False, str(e)))
        return out  # nothing else can work
    if cfg.application is not None:  # application-aware source: the provider knows what it needs on the host
        from ..core.config import get_settings
        from ..providers.application.registry import get_provider

        out.extend(get_provider(cfg.application.type).preflight(ssh, cfg, get_settings()))
        return out
    tools = ["rsync", "sha256sum", "xargs", "nice"] + (["pg_dump", "psql", "pg_dumpall"] if cfg.postgresql and cfg.postgresql.mode == "host" else [])
    if (cfg.postgresql and cfg.postgresql.mode == "docker") or cfg.docker:
        tools.append("docker")
    for t in tools:
        r = ssh.exec_shell(f"command -v {t}", check=False, timeout=30)
        out.append(Check(f"remote tool: {t}", r.ok, r.stdout.strip() or "not found"))
    pg = cfg.postgresql
    if pg and cfg.enabled_databases():
        if pg.mode != "tunnel":
            rp = RemotePostgres(ssh, pg, read_password(cfg))
            try:
                num, ver = rp.server_version()
                out.append(Check("postgresql server", True, ver or str(num)))
                for db in cfg.enabled_databases():
                    try:
                        rp.check_database(db.name)
                        out.append(Check(f"database {db.name}", True, "connect ok"))
                    except CommandError as e:
                        out.append(Check(f"database {db.name}", False, str(e), "error" if db.required else "warning"))
            except CommandError as e:
                out.append(Check("postgresql server", False, str(e)))
        else:
            out.append(Check("postgresql (tunnel)", True, "verified during backup", "warning"))
    if cfg.docker:
        out.extend(_docker_checks(cfg, ssh))
    for d in cfg.directories:
        r = ssh.exec_shell(f"test -d {_q(d.remote_path)} && test -r {_q(d.remote_path)} && test -x {_q(d.remote_path)}", check=False, timeout=30)
        out.append(Check(f"directory {d.name}", r.ok, d.remote_path if r.ok else f"not readable: {d.remote_path}", "error" if d.required else "warning"))
    c_tmp = ssh.exec_shell(f"test -d {_q(c.remote_tmp_dir)} && test -w {_q(c.remote_tmp_dir)}", check=False, timeout=30)
    out.append(Check("remote temp dir writable", c_tmp.ok, c.remote_tmp_dir))
    return out


def _docker_checks(cfg: SourceConfig, ssh: SSHClient) -> list[Check]:
    dc = cfg.docker
    assert dc
    out: list[Check] = []
    rd = RemoteDocker(ssh, dc)
    try:
        out.append(Check("docker daemon", True, f"server {rd.version()}"))
    except CommandError as e:
        return [Check("docker daemon", False, f"not reachable by the SSH user (docker group / socket permission?): {e}")]
    for name in dc.containers:
        try:
            rd.inspect(name)
            out.append(Check(f"container {name}", True, "found"))
        except CommandError as e:
            out.append(Check(f"container {name}", False, str(e)))
    for name in dc.volumes:
        ok = rd.volume_exists(name)
        out.append(Check(f"volume {name}", ok, "found" if ok else "not found"))
    if dc.volumes or dc.include_volumes:
        ok = rd.image_exists(dc.helper_image)
        out.append(Check(f"helper image {dc.helper_image}", ok, "present" if ok else "not present on the host (it is never pulled automatically): docker pull it first"))
    for f in dc.compose_files:
        r = ssh.exec_shell(f"test -f {_q(f)} && test -r {_q(f)}", check=False, timeout=30)
        out.append(Check(f"compose file {f}", r.ok, "readable" if r.ok else "not readable"))
    if dc.consistency != "none":
        out.append(Check("docker consistency", True, f"{dc.consistency} will interrupt: {', '.join(dc.containers)}", "warning"))
    return out


def _q(s: str) -> str:
    import shlex

    return shlex.quote(s)


def blocking(checks: list[Check]) -> list[Check]:
    return [c for c in checks if not c.ok and c.severity == "error"]

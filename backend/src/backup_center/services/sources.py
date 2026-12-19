"""Source CRUD, secret file handling (write-only) and YAML import."""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from ..core.config import Settings, SourceConfig, load_config_file
from ..models import Job, Snapshot, Source, SourceRevision
from ..models.base import utcnow
from ..providers.proc import run
from ..scheduler.timeutil import next_occurrence_of_any


class SecretError(ValueError):
    pass


def secret_dir(st: Settings, source_id: str) -> Path:
    d = st.data_dir / "secrets" / source_id
    d.mkdir(parents=True, exist_ok=True)
    d.chmod(0o700)
    d.parent.chmod(0o700)
    return d


def write_secret(path: Path, content: str) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(content)
    path.chmod(stat.S_IRUSR | stat.S_IWUSR)


def validate_private_key(key: str, tmp: Path) -> None:
    if "PRIVATE KEY" not in key:
        raise SecretError("not a private key")
    write_secret(tmp, key if key.endswith("\n") else key + "\n")
    try:
        r = run(["ssh-keygen", "-y", "-f", str(tmp)], timeout=15)
        if not r.ok:
            raise SecretError("private key could not be parsed (passphrase-protected keys are not supported)")
    finally:
        tmp.unlink(missing_ok=True)


def store_secrets(st: Settings, source_id: str, cfg: dict[str, Any], *, private_key: str | None, known_hosts: str | None, pg_password: str | None) -> dict[str, Any]:
    """Write secret material to 0600 files under data/secrets and point the config at them."""
    d = secret_dir(st, source_id)
    if private_key:
        validate_private_key(private_key, d / ".keycheck")
        write_secret(d / "ssh_key", private_key if private_key.endswith("\n") else private_key + "\n")
        cfg["ssh"]["private_key_path"] = str(d / "ssh_key")
    if known_hosts:
        if not re.search(r"^\S.*?\s(ssh-|ecdsa-|sk-)\S+\s+\S+", known_hosts, re.MULTILINE):
            raise SecretError(
                "known_hosts content does not look like host key lines "
                "(expected '<host> <key-type> <base64-key>', e.g. output of `ssh-keyscan <host>`)"
            )
        write_secret(d / "known_hosts", known_hosts.strip() + "\n")
        cfg["ssh"]["known_hosts_path"] = str(d / "known_hosts")
    if pg_password is not None and cfg.get("postgresql"):
        write_secret(d / "pg_password", pg_password)
        cfg["postgresql"]["password_file"] = str(d / "pg_password")
    elif pg_password is not None and (cfg.get("application") or {}).get("type") == "postgresql_logical":
        write_secret(d / "pg_password", pg_password)
        cfg["application"]["password_file"] = str(d / "pg_password")
    return cfg


def secret_flags(cfg: SourceConfig) -> dict[str, bool]:
    return {
        "private_key_present": Path(cfg.ssh.private_key_path).is_file(),
        "known_hosts_present": Path(cfg.ssh.known_hosts_path).is_file(),
        "postgres_password_present": bool(
            (cfg.postgresql and cfg.postgresql.password_file and Path(cfg.postgresql.password_file).is_file())
            or (getattr(cfg.application, "password_file", None) and Path(str(getattr(cfg.application, "password_file"))).is_file())  # noqa: B009
        ),
    }


def upsert_source(s: Session, cfg: SourceConfig, actor: str | None) -> tuple[Source, bool]:
    data = cfg.model_dump(mode="json")
    src = s.get(Source, cfg.id)
    created = src is None
    if src is None:
        src = Source(id=cfg.id, name=cfg.name, enabled=cfg.enabled, config=data, revision=1)
        s.add(src)
        s.add(SourceRevision(source_id=cfg.id, revision=1, config=data, created_by=actor))
    elif src.config != data:
        src.revision += 1
        src.config, src.name, src.enabled = data, cfg.name, cfg.enabled
        s.add(SourceRevision(source_id=cfg.id, revision=src.revision, config=data, created_by=actor))
        src.next_run_at = None  # recompute schedule
    if cfg.enabled and cfg.schedule.enabled and src.next_run_at is None:
        src.next_run_at = next_occurrence_of_any(cfg.schedule.times, cfg.schedule.timezone, utcnow())
    return src, created


def import_yaml(s: Session, path: Path, actor: str | None, *, overwrite: bool) -> list[str]:
    fc = load_config_file(path)
    out = []
    for c in fc.sources:
        if not overwrite and s.get(Source, c.id):  # type: ignore[arg-type]
            continue
        upsert_source(s, c, actor)
        out.append(c.id)
    return out


def delete_source_row(s: Session, source_id: str) -> None:
    """Removes a source and its configuration history. The revision rows have no foreign key: leaving them behind made a re-created source with the same id collide on (source, revision)."""
    s.execute(delete(SourceRevision).where(SourceRevision.source_id == source_id))
    src = s.get(Source, source_id)
    if src is not None:
        s.delete(src)


def can_delete(s: Session, source_id: str) -> bool:
    return not (s.scalar(select(Job.id).where(Job.source_id == source_id).limit(1)) or s.scalar(select(Snapshot.id).where(Snapshot.source_id == source_id).limit(1)))

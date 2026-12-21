"""PostgreSQL logical backup: one `pg_dump --format=custom` per approved database, optional `pg_dumpall --globals-only`.

Runs inside the target container (the client therefore matches the server). Database names are always sent as one quoted libpq connection string
(never as a bare -d argument: libpq would parse `host=...` names as parameters) and never interpolated into SQL. The password reaches the container
only through the environment (`docker exec -e PGPASSWORD`, value inherited from this process), never through argv.
"""

from __future__ import annotations

import os
import re
import stat
from pathlib import Path

from .. import docker
from ..config import PgInstance
from ..manifest import Artifact
from ..util import SAFE_NAME, ExportError
from . import Ctx, Result

CONSISTENCY = {"type": "DATABASE_LOGICAL", "cross_database_atomic": False, "point_in_time_recovery": False,
               "guarantee": "Each database is consistent as of the start of its own dump. Databases are NOT consistent with each other and there is no point-in-time recovery."}  # fmt: skip


def conninfo(dbname: str) -> str:
    q = dbname.replace("\\", "\\\\").replace("'", "\\'")
    return f"dbname='{q}' application_name=backup-export connect_timeout=15"


def read_credential(cfg_dir: Path, ref: str | None) -> str | None:
    if not ref:
        return None
    p = cfg_dir / ref
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        raise ExportError("credential_missing", f"credential file {ref} does not exist") from None
    if not stat.S_ISREG(st.st_mode):
        raise ExportError("credential_unsafe", f"credential {ref} is not a regular file (symbolic links are refused)")
    if st.st_mode & 0o077 or st.st_uid not in (0, os.geteuid()):
        raise ExportError("credential_unsafe", f"credential {ref} must be owned by root and mode 0600 or stricter")
    return p.read_text().rstrip("\n")


def classify(stderr: str) -> ExportError:
    t = stderr.lower()
    if "password authentication failed" in t or "no password supplied" in t or "authentication failed" in t:
        return ExportError("pg_auth_failed", "PostgreSQL authentication failed")
    if "permission denied" in t or "must be superuser" in t or "must be owner" in t:
        return ExportError("pg_insufficient_permissions", "the backup role lacks a required privilege")
    if "does not exist" in t and "database" in t:
        return ExportError("pg_database_missing", "a configured database does not exist")
    if "could not connect" in t or "connection refused" in t or "the database system is starting up" in t or "shutting down" in t:
        return ExportError("pg_unreachable", "PostgreSQL did not accept the connection", transient=True)
    return ExportError("pg_dump_failed", "the PostgreSQL client failed: " + stderr.strip().splitlines()[-1][:200] if stderr.strip() else "the PostgreSQL client failed")


def _conn_args(p: PgInstance) -> list[str]:
    a = ["--username=" + p.username, "--no-password"]
    if p.host:
        a += ["--host=" + p.host, "--port=" + str(p.port)]
    return a


def _psql(ctx: Ctx, ct: str, p: PgInstance, dbname: str, sql: str, env: dict[str, str]) -> str:
    rc, out, err = docker.exec_run(ct, ["psql", "-X", "-tA", *_conn_args(p), "--dbname=" + conninfo(dbname), "-c", sql], env=env, timeout=120, deadline=ctx.deadline)
    if rc != 0:
        raise classify(err)
    return out.decode().strip()


def check_listing(text: str, db: str) -> int:
    """Validates `pg_restore --list` output: a real archive header, the right database, and at least the header's own TOC. An EMPTY database is valid
    (no selected entries). Returns the number of listed objects."""
    hdr = re.search(r"^;\s+TOC Entries:\s*(\d+)", text, re.MULTILINE)
    name = re.search(r"^;\s+dbname:\s*(.*)$", text, re.MULTILINE | re.IGNORECASE)
    if not hdr or int(hdr.group(1)) < 1:
        raise ExportError("archive_invalid", "pg_restore --list did not show an archive header")
    if name and name.group(1).strip() != db:
        raise ExportError("archive_invalid", "the archive belongs to a different database than the one configured")
    return sum(1 for ln in text.splitlines() if ln and not ln.startswith(";"))


def artifact_name(db: str, index: int) -> str:
    """The database's own name when it is a safe file name; otherwise a neutral name (the manifest maps it back). Never derived from unsafe input."""
    return f"{db}.dump" if SAFE_NAME.match(db) and not db.startswith(".") else f"db{index:03d}.dump"


def generate_instance(ctx: Ctx, p: PgInstance) -> Result:
    secret = read_credential(ctx.cfg.credentials_dir, p.credential_ref)
    env = {"PGPASSWORD": secret} if secret else {}
    ctx.stage(3, f"Resolving the PostgreSQL container ({p.target.container or str(p.target.project) + '/' + str(p.target.service)})")
    ct = docker.resolve(p.target)
    first = p.databases[0]
    ctx.stage(4, f"Running pg_dump for {len(p.databases)} database(s)")
    server = _psql(ctx, ct, p, first, "show server_version", env)
    rc, out, err = docker.exec_run(ct, ["pg_dump", "--version"], timeout=60, deadline=ctx.deadline)
    client = out.decode().strip()
    cm, sm = re.search(r"(\d+)", client), re.match(r"(\d+)", server)
    if not cm or not sm or int(cm.group(1)) < int(sm.group(1)):
        raise ExportError("pg_client_too_old", f"pg_dump in the container ({client or 'unknown'}) is older than the server ({server}): refusing to produce an unreliable dump")
    arts: list[Artifact] = []
    dbmeta: list[dict] = []
    warnings: list[str] = []
    checks: list[dict] = []
    for i, db in enumerate(p.databases, 1):
        name = artifact_name(db, i)
        part = ctx.staging / (name + ".partial")
        exts = _psql(ctx, ct, p, db, "select coalesce(string_agg(extname, ',' order by extname), '') from pg_extension", env)  # also proves connect + permission
        size = _psql(ctx, ct, p, db, "select pg_database_size(current_database())", env)
        ctx.log.info("pg_dump %s/%s", p.id, name)
        rc, _, err = docker.exec_run(ct, ["pg_dump", "--format=custom", f"--compress={p.compression}", *_conn_args(p), "--dbname=" + conninfo(db)], env=env, stdout_path=part, timeout=ctx.remaining(), deadline=ctx.deadline)
        if rc != 0:
            part.unlink(missing_ok=True)
            raise classify(err)
        # structural check with the container's own pg_restore: the archive must list, name its database, and contain entries
        rc, listing, err = docker.exec_run(ct, ["pg_restore", "--list"], stdin_path=part, timeout=600, deadline=ctx.deadline)
        try:
            if rc != 0:
                raise ExportError("archive_invalid", "pg_restore --list failed")
            n_entries = check_listing(listing.decode(errors="replace"), db)
        except ExportError:
            part.unlink(missing_ok=True)
            raise ExportError("archive_invalid", f"the dump of {name} does not list correctly (pg_restore --list)") from None
        checks.append({"name": name, "check": "pg_restore --list", "ok": True, "entries": n_entries})
        final = ctx.staging / name
        part.rename(final)
        arts.append(Artifact(name, final, "database_dump", meta={"database": db}))
        dbmeta.append({"name": db, "artifact": name, "size_bytes": int(size or 0), "extensions": [e for e in exts.split(",") if e]})
    ctx.stage(5, "Collecting roles and recovery metadata" if p.globals_backup else "Collecting recovery metadata")
    if p.globals_backup:
        part = ctx.staging / "globals.sql.partial"
        cmd = ["pg_dumpall", "--globals-only", *_conn_args(p), "--dbname=" + conninfo(first)] + ([] if p.globals_role_passwords else ["--no-role-passwords"])
        rc, _, err = docker.exec_run(ct, cmd, env=env, stdout_path=part, timeout=600, deadline=ctx.deadline)
        if rc != 0 or not part.exists() or part.stat().st_size == 0:
            part.unlink(missing_ok=True)
            raise classify(err) if rc != 0 else ExportError("archive_invalid", "pg_dumpall produced an empty file")
        final = ctx.staging / "globals.sql"
        part.rename(final)
        arts.append(Artifact("globals.sql", final, "globals", required=True, sensitive=p.globals_role_passwords, meta={"role_password_hashes": p.globals_role_passwords}))
        checks.append({"name": "globals.sql", "check": "non-empty", "ok": True})
    else:
        warnings.append("roles and tablespaces (globals) are not part of this export")
    return Result(arts, dict(CONSISTENCY), {"postgresql_version": server, "client_version": client, "databases": dbmeta, "globals_included": p.globals_backup,
                  "recovery_prerequisites": ["a PostgreSQL server of the same or a newer major version", "roles referenced by object ownership (restore globals.sql first, or create them)", "the listed extensions"]},
                  warnings, {"structure": checks, "restore_tested": False})  # fmt: skip

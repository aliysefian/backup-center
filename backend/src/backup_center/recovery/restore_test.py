"""Isolated PostgreSQL restore verification (Levels 4 and 5).

Restores each dump into a unique temporary database on the dedicated restore-db service (no production
credentials, no production network, no published port), validates, and always drops the database again.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from pathlib import Path

import psycopg
from psycopg import sql

from ..core.config import DatabaseConfig, Settings
from ..core.paths import UnsafePathError, safe_join
from ..providers.postgresql.local import client_dir
from ..providers.proc import run


class RestoreTestFailed(RuntimeError):
    def __init__(self, msg: str, result: dict):
        super().__init__(msg)
        self.result = result


def _password(s: Settings) -> str:
    return s.restore_db_password_file.read_text().strip()


def _connect(s: Settings, dbname: str, autocommit: bool = True) -> psycopg.Connection:
    return psycopg.connect(
        host=s.restore_db_host, port=s.restore_db_port, user=s.restore_db_user, password=_password(s),
        dbname=dbname, autocommit=autocommit, connect_timeout=15,
    )  # fmt: skip


def restore_db_ready(s: Settings) -> tuple[bool, str]:
    try:
        with _connect(s, "postgres") as c:
            row = c.execute("show server_version").fetchone()
            return True, f"PostgreSQL {row[0] if row else '?'}"
    except Exception as e:  # noqa: BLE001
        return False, f"{type(e).__name__}: {e}"[:300]


def _split(name: str) -> tuple[str, str]:
    return tuple(name.split(".", 1)) if "." in name else ("public", name)  # type: ignore[return-value]


def run_restore_test(
    s: Settings, job_id: str, db: DatabaseConfig, dump: Path, dump_meta: dict, media_dirs: dict[str, Path],
    *, should_cancel: Callable[[], bool] | None = None, log: Callable[[str, str], None] = lambda lvl, m: None,
) -> dict:  # fmt: skip
    """Returns a result dict; raises RestoreTestFailed (with the partial result) on any failed check."""
    safe = re.sub(r"[^a-z0-9_]", "_", db.name.lower())[:30]
    tmpdb = f"rt_{job_id.replace('-', '')[:12]}_{safe}"
    res: dict = {"database": db.name, "temp_database": tmpdb, "checks": [], "warnings": [], "status": "failed"}
    t0 = time.monotonic()
    created = False
    try:
        with _connect(s, "postgres") as admin:
            row = admin.execute("show server_version_num").fetchone()
            srv_num = int(row[0]) if row else 0
            res["restore_server_version"] = srv_num
            src_major = int(dump_meta.get("server_major") or 0)
            if src_major and srv_num // 10000 < src_major:
                raise RestoreTestFailed(f"restore server (PG {srv_num // 10000}) is older than the source (PG {src_major})", res)
            missing_ext = []
            avail = {r[0] for r in admin.execute("select name from pg_available_extensions").fetchall()}
            for ext in dump_meta.get("extensions", []):
                if ext != "plpgsql" and ext not in avail:
                    missing_ext.append(ext)
            res["extensions_required"] = dump_meta.get("extensions", [])
            if missing_ext:
                raise RestoreTestFailed(f"required extensions not available on restore server: {missing_ext}", res)
            admin.execute(sql.SQL("create database {}").format(sql.Identifier(tmpdb)))
            created = True

        log("INFO", f"restoring {db.name} into temporary database {tmpdb}")
        argv = [
            str(client_dir() / "pg_restore"), "--exit-on-error", "--no-owner", "--no-privileges",
            "--host", s.restore_db_host, "--port", str(s.restore_db_port), "--username", s.restore_db_user,
            "--no-password", "--dbname", tmpdb, str(dump),
        ]  # fmt: skip
        r = run(argv, env={"PGPASSWORD": _password(s)}, timeout=s.restore_timeout_seconds, should_cancel=should_cancel)
        res["restore_exit_status"] = r.returncode
        res["restore_duration_s"] = round(r.duration, 2)
        if r.stderr.strip():
            res["warnings"].append(r.stderr.strip()[-1000:])
        if r.timed_out:
            raise RestoreTestFailed(f"pg_restore exceeded {s.restore_timeout_seconds}s", res)
        if r.returncode != 0:
            raise RestoreTestFailed(f"pg_restore failed (exit {r.returncode}): {r.tail(800)}", res)

        with _connect(s, tmpdb, autocommit=False) as c:
            c.execute("set transaction read only")  # must precede any other statement in the transaction
            c.execute("set local statement_timeout = '120s'")
            tables = c.execute(
                "select schemaname, tablename from pg_tables where schemaname not in ('pg_catalog','information_schema') order by 1,2"
            ).fetchall()  # fmt: skip
            schemas = [r[0] for r in c.execute(
                "select nspname from pg_namespace where nspname not like 'pg\\_%' and nspname <> 'information_schema' order by 1"
            ).fetchall()]  # fmt: skip
            exts = [r[0] for r in c.execute("select extname from pg_extension order by 1").fetchall()]
            res.update(
                schemas=schemas, tables=[f"{a}.{b}" for a, b in tables], table_count=len(tables), extensions=exts,
            )  # fmt: skip
            checks: list[dict] = res["checks"]

            def chk(name: str, ok: bool, detail: str = "") -> None:
                checks.append({"name": name, "ok": ok, "detail": detail})

            for sch in db.required_schemas:
                chk(f"schema {sch}", sch in schemas)
            tabset = {f"{a}.{b}" for a, b in tables}
            for t in db.required_tables:
                sch, tn = _split(t)
                chk(f"table {sch}.{tn}", f"{sch}.{tn}" in tabset)
            for e in db.required_extensions:
                chk(f"extension {e}", e in exts)
            for tname, minimum in db.min_row_counts.items():
                sch, tn = _split(tname)
                if f"{sch}.{tn}" not in tabset:
                    chk(f"row count {tname}", False, "table missing")
                    continue
                n = c.execute(sql.SQL("select count(*) from {}.{}").format(sql.Identifier(sch), sql.Identifier(tn))).fetchone()
                cnt = int(n[0]) if n else 0
                chk(f"row count {tname} >= {minimum}", cnt >= minimum, f"{cnt} rows")
            for q in db.queries:
                rows = c.execute(sql.SQL(q.sql)).fetchall()  # type: ignore[arg-type]  # validated SELECT/WITH only
                ok, detail = True, f"{len(rows)} row(s)"
                if q.min_rows is not None and len(rows) < q.min_rows:
                    ok = False
                if q.equals is not None:
                    got = str(rows[0][0]) if rows and rows[0] else None
                    ok = ok and got == q.equals
                    detail += f", first value {got!r}"
                chk(f"query {q.name}", ok, detail)
            for ref in db.media_references:
                base = media_dirs.get(ref.directory)
                rows = c.execute(sql.SQL(ref.query + f" limit {int(ref.sample_limit)}")).fetchall()  # type: ignore[arg-type]
                missing = 0
                for (val,) in rows:
                    rel = str(val or "")
                    if ref.strip_prefix and rel.startswith(ref.strip_prefix):
                        rel = rel[len(ref.strip_prefix):]
                    rel = rel.lstrip("/")
                    try:
                        if base is None or not safe_join(base, rel).exists():
                            missing += 1
                    except UnsafePathError:
                        missing += 1
                ratio = missing / len(rows) if rows else 0.0
                chk(f"media references {ref.name}", ratio <= ref.max_missing_ratio, f"{missing}/{len(rows)} referenced files missing")
            # referential integrity: all FK constraints were created and validated by pg_restore (--exit-on-error)
            fk = c.execute("select count(*) from pg_constraint where contype='f' and convalidated").fetchone()
            res["foreign_keys_validated"] = int(fk[0]) if fk else 0
            c.rollback()
        failed = [x for x in res["checks"] if not x["ok"]]
        res["status"] = "failed" if failed else "passed"
        res["duration_s"] = round(time.monotonic() - t0, 2)
        if failed:
            raise RestoreTestFailed("validation failed: " + "; ".join(f"{x['name']} ({x['detail']})" for x in failed), res)
        return res
    except RestoreTestFailed as e:
        e.result["duration_s"] = round(time.monotonic() - t0, 2)
        e.result["error"] = str(e)
        raise
    except Exception as e:
        res["duration_s"] = round(time.monotonic() - t0, 2)
        res["error"] = f"{type(e).__name__}: {e}"[:800]
        raise RestoreTestFailed(res["error"], res) from e
    finally:
        if created:
            try:
                with _connect(s, "postgres") as admin:
                    admin.execute(sql.SQL("drop database if exists {} with (force)").format(sql.Identifier(tmpdb)))
            except Exception as e:  # noqa: BLE001
                log("WARNING", f"could not drop temporary database {tmpdb}: {e}")

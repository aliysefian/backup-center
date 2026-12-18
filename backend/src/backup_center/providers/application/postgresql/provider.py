"""PostgreSQL logical backup provider (Docker / Docker Compose): `pg_dump --format=custom` per database and an optional
`pg_dumpall --globals-only`, generated on the production host as detached, individually checkpointed jobs.

What it guarantees, and what it does not: every dump is a consistent snapshot of ONE database (pg_dump runs in a single transaction); the
dumps of different databases, and the globals, are taken one after another and are not mutually consistent; there is no point-in-time
recovery, no WAL and no physical copy. PostgreSQL is never paused, stopped or reconfigured.
"""

from __future__ import annotations

import json
import re
import shlex
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ....core.config import DatabaseConfig, PostgresConfig, PostgresLogicalConfig, Settings, SourceConfig
from ....core.logging import redact
from ...infrastructure.docker import safe_part
from ...postgresql.local import installed_majors, list_archive
from ...postgresql.remote import RemotePostgres
from ...proc import CommandError
from ...ssh.client import SSHClient
from .. import detached
from ..base import ApplicationBackupProvider, Check, ConsistencyClass, ProviderCapabilities, ProviderContext, RemoteArtifact, VerificationReport
from ..containers import ContainerRef
from ..stages import RemoteStateUnknown, StageError, TransientStageError
from . import sql

POLL_SECONDS = 10
NOSTART_GRACE_SECONDS = 120
KIND_DUMP, KIND_GLOBALS, KIND_INFO = "database_dump", "globals", "configuration"
GUARANTEE = (
    "Logical backup: each database was dumped with pg_dump in a single consistent transaction, so every dump is a consistent snapshot of "
    "that one database. The dumps of different databases and the globals were taken one after another and are NOT mutually consistent. "
    "This is not a point-in-time backup: there is no WAL archiving and no point-in-time recovery, changes made after each snapshot are not "
    "included, and consistency with application files (media, uploads) is not guaranteed. A matching checksum proves transfer integrity, "
    "not that the database can be restored; restore verification is reported separately."
)


def now() -> datetime:
    return datetime.now(UTC)


def sleep(seconds: float) -> None:
    time.sleep(seconds)


class DumpFailed(StageError):
    code = "pg_dump_failed"


class LogicalPostgres(RemotePostgres):
    """RemotePostgres (existing command construction, password on SSH stdin) adapted to a container reached by id, optional Unix-socket access,
    a password that may live in a Docker secret inside the container, and database names that are always passed as a quoted conninfo."""

    def __init__(self, ssh: SSHClient, app: PostgresLogicalConfig, cid: str, password: str | None):
        cfg = PostgresConfig(
            mode="docker", host="localhost", port=app.port, username=app.username, docker_container=cid, compression=app.compression, nice=app.nice,
            globals_role_passwords=app.globals_role_passwords, backup_globals=app.globals_enabled, databases=[DatabaseConfig(name="postgres")],
        )  # fmt: skip
        super().__init__(ssh, cfg, password)
        self.app, self.cid = app, cid
        self.container_nice = app.nice > 0

    def _conn_args(self) -> list[str]:
        args = ["--port", str(self.app.port), "--username", self.app.username]
        return [*(["--host", self.app.host] if self.app.host else []), *args]

    def tool_argv(self, tool: str, args: list[str], *, nice: bool = False) -> list[str]:
        """`docker exec -i -e PGPASSWORD <container> [sh -c '<read the Docker secret>'] [nice] <tool> <args>`."""
        inner = [*(["nice", "-n", str(self.app.nice)] if nice and self.container_nice else []), tool, *args]
        if self.app.auth == "container_file":
            assert self.app.container_password_file
            inner = ["sh", "-c", 'PGPASSWORD="$(cat "$1")"; export PGPASSWORD; shift; exec "$@"', "sh", self.app.container_password_file, *inner]
        return ["docker", "exec", "-i", "-e", "PGPASSWORD", self.cid, *inner]

    def _tool(self, tool: str, args: list[str]) -> list[str]:
        return self.tool_argv(tool, args)

    def query(self, dbname: str, statement: str, *, timeout: float = 120) -> str:
        args = [*self._conn_args(), "--dbname", sql.conninfo(dbname), "--no-psqlrc", "--no-password", "-X", "-A", "-t", "-F", sql.SEP, "-v", "ON_ERROR_STOP=1", "-c", statement]
        return self._run(self._tool("psql", args), timeout=timeout, nice=False).stdout

    def server_version(self) -> tuple[int, str]:
        out = self.query(self.app.maintenance_database, sql.SERVER_SQL, timeout=60).strip().split(sql.SEP)
        return int(out[0]), out[1] if len(out) > 1 else ""

    def dump_argv(self, dbname: str) -> list[str]:
        args = [*self._conn_args(), "--format=custom", f"--compress={self.app.compression}", "--no-password", f"--lock-wait-timeout={self.app.lock_wait_timeout_seconds}s", "--dbname", sql.conninfo(dbname)]
        return self.tool_argv("pg_dump", args, nice=True)

    def globals_argv(self) -> list[str]:
        args = [*self._conn_args(), "--globals-only", "--no-password", "--database", sql.conninfo(self.app.maintenance_database)]
        if not self.app.globals_role_passwords:
            args.append("--no-role-passwords")
        return self.tool_argv("pg_dumpall", args, nice=True)


def instance_lock(remote_tmp_dir: str, cid: str, slot: int) -> str:
    return f"{remote_tmp_dir.rstrip('/')}/bc-pg-{safe_part(cid)[:40]}.{slot}.lock"


class PostgresLogicalProvider(ApplicationBackupProvider):
    subdir = "postgresql"
    display_name = "PostgreSQL"
    capabilities = ProviderCapabilities(
        key="postgresql_logical", display_name="PostgreSQL logical backup", config_model=PostgresLogicalConfig, deployment_types=("docker", "docker-compose"),
        consistency_classes=(ConsistencyClass.DATABASE_LOGICAL,),
        verification_methods=("sha256 source vs destination", "pg_restore --list (table of contents, database identity, versions)", "required extensions and global objects", "optional isolated restore"),
    )  # fmt: skip

    # ------------------------------------------------------------------------------------------------ helpers
    def _app(self, cfg: SourceConfig) -> PostgresLogicalConfig:
        app = cfg.application
        assert isinstance(app, PostgresLogicalConfig)
        return app

    def _password(self, app: PostgresLogicalConfig) -> str | None:
        if app.auth == "password_file":
            if not app.password_file or not Path(app.password_file).is_file():
                raise StageError("the PostgreSQL password is not stored for this source (auth: password_file)", "pg_auth_failed")
            return Path(app.password_file).read_text().strip()
        return None

    def _pg(self, ssh: SSHClient, app: PostgresLogicalConfig, cid: str) -> LogicalPostgres:
        return LogicalPostgres(ssh, app, cid, self._password(app))

    def _state(self, ctx: ProviderContext) -> dict[str, Any]:
        return dict(ctx.store.get()["info"].get("pg") or {})

    def _save(self, ctx: ProviderContext, pg: dict[str, Any]) -> None:
        ctx.store.merge("info", pg=pg)

    def own_name(self, execution_id: str) -> str | None:
        return "bc-pg-" + execution_id.replace("-", "")[:12]

    def resource_for(self, a: RemoteArtifact) -> tuple[str, str]:
        if a.kind == KIND_DUMP:
            return ("database", str(a.meta.get("database") or a.name))
        if a.kind == KIND_GLOBALS:
            return ("globals", "globals")
        return ("appconfig", a.name)

    def tolerates_failure(self, a: RemoteArtifact) -> bool:
        return a.kind in (KIND_DUMP, KIND_GLOBALS)

    def discover(self, ssh: SSHClient, hint: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Read-only inventory of ONE instance (the one this source points at): version, databases with size / owner / encoding / locale /
        extensions, and whether the configured account could back each of them up completely. Only reports success after real catalog queries."""
        cfg = (hint or {}).get("cfg")
        if cfg is None:
            return []
        app = self._app(cfg)
        cid = ContainerRef(app).resolve(ssh)
        pg = self._pg(ssh, app, cid)
        num, ver = pg.server_version()
        found = sql.parse_databases(pg.query(app.maintenance_database, sql.LIST_DATABASES_SQL))
        hidden = int(pg.query(app.maintenance_database, sql.HIDDEN_DATABASES_SQL).strip() or "0")
        role = pg.query(app.maintenance_database, sql.ROLE_SQL).strip().split(sql.SEP)
        scope = sql.compute_scope(found, app)
        dbs = []
        for d in found:
            row: dict[str, Any] = {"name": d.name, "size_bytes": d.size_bytes, "owner": d.owner, "encoding": d.encoding, "collate": d.collate, "ctype": d.ctype, "can_connect": d.can_connect,
                                   "approved": d.name in app.databases, "excluded": d.name in app.exclude_databases, "in_scope": d.name in scope.selected, "extensions": [], "backup_ready": None, "problems": []}  # fmt: skip
            if d.can_connect:
                try:
                    row["extensions"] = [ln.split(sql.SEP)[0] for ln in pg.query(d.name, sql.EXTENSIONS_SQL).strip().splitlines() if ln]
                    t, q, sc, rls, blobs = (int(x) for x in pg.query(d.name, sql.PERMISSION_SQL).strip().split(sql.SEP))
                    row["large_objects"] = blobs
                    for n, label in ((t, "table(s) the backup role cannot SELECT"), (q, "sequence(s) it cannot read"), (sc, "schema(s) without USAGE"),
                                     (rls, "row-level-security table(s) it cannot bypass")):  # fmt: skip
                        if n:
                            row["problems"].append(f"{n} {label}")
                    row["backup_ready"] = not row["problems"]
                except (CommandError, ValueError) as e:
                    row["problems"].append(redact(str(e))[:200])
                    row["backup_ready"] = False
            dbs.append(row)
        return [{
            "instance": {"container": app.container or app.compose_service, "server_version": ver, "server_num": num, "client_version": pg.tool_version("pg_dump").strip(), "user": app.username,
                         "superuser": bool(role and role[0] == "t"), "bypass_rls": bool(len(role) > 1 and role[1] == "t"), "port": app.port, "confirmed": True, "unsupported_names": hidden},
            "databases": dbs, "scope": scope.as_dict(),
        }]  # fmt: skip

    def validate(self, cfg: SourceConfig) -> list[str]:
        app = self._app(cfg)
        errs = []
        if not app.databases and not app.auto_include_new:
            errs.append("no database is approved: select at least one database or enable auto_include_new")
        return errs

    # ------------------------------------------------------------------------------------------------ preflight
    def preflight(self, ssh: SSHClient, cfg: SourceConfig, settings: Settings, *, own_name: str | None = None, resuming: bool = False) -> list[Check]:
        app = self._app(cfg)
        out: list[Check] = []
        for t in ("docker", "flock", "setsid", "nohup", "sha256sum", "rsync", "df", "mkdir"):
            r = ssh.exec_shell(f"command -v {t}", check=False, timeout=30)
            out.append(Check(f"remote tool: {t}", r.ok, r.stdout.strip() or "not found"))
        if not all(c.ok for c in out):
            return out
        try:
            out.append(Check("docker daemon", True, f"server {ssh.exec(['docker', 'version', '--format', '{{.Server.Version}}'], timeout=60).stdout.strip()}"))
        except CommandError as e:
            return [*out, Check("docker daemon", False, f"not reachable by the SSH user (docker group / socket permission?): {str(e)[:200]}")]
        ref = ContainerRef(app)
        if app.deployment == "docker-compose":
            r = ssh.exec_shell(f"test -r {shlex.quote(app.compose_file or '')}", check=False, timeout=30)
            out.append(Check(f"compose file {app.compose_file}", r.ok, "readable" if r.ok else "not readable"))
        try:
            cid = ref.resolve(ssh)
            info = json.loads(ssh.exec(["docker", "inspect", "--type", "container", cid], timeout=60).stdout)[0]
        except (CommandError, ValueError, IndexError) as e:
            return [*out, Check("postgresql container", False, str(e)[:300])]
        st = info.get("State") or {}
        running = bool(st.get("Running")) and not st.get("Paused")
        out.append(Check("postgresql container running", running, f"{info.get('Name', '').lstrip('/')} ({st.get('Status')})"))
        if not running:
            return out
        health = (st.get("Health") or {}).get("Status")
        if health:
            out.append(Check("container health", health == "healthy", health, "warning"))
        pg = LogicalPostgres(ssh, app, cid, None)
        probe = ssh.exec(["docker", "exec", cid, "sh", "-c", "for t in pg_dump pg_dumpall pg_restore psql pg_isready nice; do command -v $t >/dev/null 2>&1 && echo $t; done"], check=False, timeout=60)
        have = set(probe.stdout.split())
        for t in ("pg_dump", "psql") + (("pg_dumpall",) if app.globals_enabled else ()):
            out.append(Check(f"client tool {t} in the container", t in have, "present" if t in have else "missing: Backup Center never installs packages into production containers"))
        if not {"pg_dump", "psql"} <= have:
            return out
        if "nice" not in have and app.nice > 0:
            pg.container_nice = False
            out.append(Check("nice in the container", False, "not available: the dump runs without CPU priority lowering", "warning"))
        if "pg_isready" in have:
            r = ssh.exec(["docker", "exec", cid, "pg_isready", *(["-h", app.host] if app.host else []), "-p", str(app.port)], check=False, timeout=30)
            out.append(Check("postgresql accepts connections", r.returncode == 0, r.stdout.strip() or "no answer"))
        try:
            pgp = self._pg(ssh, app, cid)
            num, ver = pgp.server_version()
            out.append(Check("authentication and server version", True, f"{ver.split(',')[0]} (as {app.username})"))
        except (CommandError, StageError) as e:
            code = sql.classify_failure(str(e))
            return [*out, Check("authentication", False, f"{code}: {redact(str(e))[:300]}")]
        cv = pgp.tool_version("pg_dump")
        m = re.search(r"(\d+)(?:\.\d+)?\s*$", cv.split("\n")[0]) or re.search(r"(\d+)", cv)
        client_major = int(m.group(1)) if m else 0
        server_major = num // 10000
        out.append(Check("pg_dump version", client_major >= server_major, f"{cv.strip()} for a PG {server_major} server" + ("" if client_major >= server_major else ": the client is older than the server, its dumps would be refused or incomplete")))
        local = installed_majors()
        if local and max(local) < client_major:
            out.append(Check("local pg_restore", False, f"the backup server has PostgreSQL client tools up to {max(local)}, but this dump format is from {client_major}: verification of the archives will fail until the backup server image is updated", "warning"))
        try:
            role = pgp.query(app.maintenance_database, sql.ROLE_SQL, timeout=60).strip().split(sql.SEP)
            superuser = role and role[0] == "t"
            if app.globals_enabled and app.globals_role_passwords and not superuser:
                out.append(Check("globals with role passwords", False, "reading role password hashes needs a superuser: disable globals_role_passwords or use a suitable account"))
            if app.globals_enabled and not app.globals_role_passwords:
                out.append(Check("globals without password hashes", True, "pg_dumpall --globals-only --no-role-passwords"))
            found = sql.parse_databases(pgp.query(app.maintenance_database, sql.LIST_DATABASES_SQL, timeout=120))
            hidden = int(pgp.query(app.maintenance_database, sql.HIDDEN_DATABASES_SQL, timeout=60).strip() or "0")
        except (CommandError, StageError) as e:
            return [*out, Check("database inventory", False, redact(str(e))[:300])]
        if hidden:
            out.append(Check("unsupported database names", False, f"{hidden} database(s) have control characters in their names and cannot be addressed safely: they are skipped", "warning"))
        scope = sql.compute_scope(found, app)
        out.append(Check("databases in scope", bool(scope.selected), f"{len(scope.selected)} selected: {', '.join(scope.selected[:8])}" if scope.selected else "none: approve at least one database"))
        if scope.new_unprotected:
            out.append(Check("new unprotected databases", False, f"{len(scope.new_unprotected)} not approved: {', '.join(scope.new_unprotected[:8])}", "warning"))
        if scope.missing_approved:
            out.append(Check("approved databases not found", False, ", ".join(scope.missing_approved[:8]), "warning"))
        if scope.inaccessible:
            out.append(Check("databases the backup role cannot connect to", False, ", ".join(scope.inaccessible[:8]), "warning"))
        need = sql.estimate_staging_bytes([d.size_bytes for d in found if d.name in scope.selected], app.compression)
        r = ssh.exec_shell(f"df -Pk {shlex.quote(cfg.ssh.remote_tmp_dir)} | tail -n 1", check=False, timeout=30)
        parts = r.stdout.split()
        free = int(parts[3]) * 1024 if r.ok and len(parts) >= 4 and parts[3].isdigit() else None
        if free is None:
            out.append(Check("remote staging space", False, "could not read the free space of the staging directory", "warning"))
        else:
            out.append(Check("remote staging space", free >= need, f"free {free // 1024**2} MiB, conservative estimate {need // 1024**2} MiB (not the same as the databases' size)"))
        return out

    # ------------------------------------------------------------------------------------------------ lock / prepare
    def prepare(self, ctx: ProviderContext) -> dict[str, Any]:
        app: PostgresLogicalConfig = ctx.app
        self._sweep_orphans(ctx)
        from ..gitlab import remote as glr  # ensure_dir is generic (mkdir -p -m 700, never rm)

        glr.ensure_dir(ctx.ssh, ctx.remote_dir)
        ref = ContainerRef(app)
        cid = ref.resolve(ctx.ssh)
        pg = self._pg(ctx.ssh, app, cid)
        state = self._state(ctx)
        if state.get("databases"):  # resumed execution: the scope and every checkpoint stay as they were
            return {"resumed": True, "databases": list(state["databases"])}
        try:
            num, ver = pg.server_version()
            client = pg.tool_version("pg_dump").strip()
            found = sql.parse_databases(pg.query(app.maintenance_database, sql.LIST_DATABASES_SQL))
        except CommandError as e:
            if e.transient:
                raise
            raise StageError(redact(str(e))[:500], sql.classify_failure(str(e))) from e
        scope = sql.compute_scope(found, app)
        by = {d.name: d for d in found}
        dbs: dict[str, Any] = {}
        for i, name in enumerate(scope.selected):
            d = by[name]
            entry: dict[str, Any] = {
                "name": name, "idx": i + 1, "tag": f"db{i + 1:03d}", "file": f"{i + 1:03d}-{safe_part(name)}.dump", "state": "pending", "db_size_bytes": d.size_bytes,
                "owner": d.owner, "encoding": d.encoding, "collate": d.collate, "ctype": d.ctype,
            }  # fmt: skip
            try:
                perm = pg.query(name, sql.PERMISSION_SQL).strip().split(sql.SEP)
                tables, seqs, schemas, rls, blobs = (int(x) for x in perm)
                entry["permissions"] = {"tables_unreadable": tables, "sequences_unreadable": seqs, "schemas_without_usage": schemas, "rls_tables_not_bypassable": rls, "large_objects": blobs}
                problems = []
                if tables:
                    problems.append(f"{tables} table(s) the backup role cannot SELECT")
                if seqs:
                    problems.append(f"{seqs} sequence(s) it cannot read")
                if schemas:
                    problems.append(f"{schemas} schema(s) without USAGE")
                if rls:
                    problems.append(f"{rls} table(s) with row-level security that the role cannot bypass (BYPASSRLS or superuser is needed, otherwise rows would be missing)")
                if problems:
                    entry.update(state="failed", error={"code": "pg_insufficient_permissions", "message": "; ".join(problems)})
                ext = pg.query(name, sql.EXTENSIONS_SQL).strip().splitlines()
                entry["extensions"] = [e.split(sql.SEP)[0] for e in ext if e]
            except (CommandError, StageError, ValueError) as e:
                code = sql.classify_failure(str(e))
                entry.update(state="failed", error={"code": code, "message": redact(str(e))[:400]})
            dbs[name] = entry
        pgstate = {
            "cid": cid, "server_version": ver, "server_num": num, "client_version": client, "scope": scope.as_dict(), "databases": dbs, "order": scope.selected,
            "globals": {"enabled": app.globals_enabled, "state": "pending" if app.globals_enabled else "disabled", "tag": "globals", "file": "globals.sql", "role_passwords": app.globals_role_passwords},
            "maintenance_database": app.maintenance_database,
        }  # fmt: skip
        self._save(ctx, pgstate)
        for name in scope.new_unprotected:
            ctx.log("WARNING", f"database {name!r} exists but is not approved: it is NOT backed up")
        if scope.new_unprotected:
            self._notify_new(ctx, scope.new_unprotected)
        blocked = [n for n, d in dbs.items() if d["state"] == "failed"]
        for n in blocked:
            ctx.warn(f"database {n!r} cannot be backed up: {dbs[n]['error']['message']}")
        return {"databases": list(dbs), "blocked": blocked, "new_unprotected": scope.new_unprotected, "missing_approved": scope.missing_approved, "server_version": ver}

    def _notify_new(self, ctx: ProviderContext, names: list[str]) -> None:
        from ....monitoring import notify

        try:
            notify.notify("infra_new_unprotected_database", f"New unprotected PostgreSQL database(s): {ctx.cfg.name}", ", ".join(names[:20]), source_id=ctx.cfg.id,
                          dedup_key=f"infra_new_unprotected_database:{ctx.cfg.id}:{','.join(sorted(names))}")  # fmt: skip
        except Exception:  # noqa: BLE001
            ctx.log("WARNING", "notification about new databases could not be sent")

    def _sweep_orphans(self, ctx: ProviderContext) -> None:
        """Finished or dead earlier executions of this source: remove their private directory. One that is still dumping blocks this run."""
        from ..gitlab import remote as glr
        from ..stages import ExecutionStore, executions_for_source

        for ex in executions_for_source(ctx.cfg.id, uncleaned_only=True):
            if ex["id"] == ctx.execution_id or ex["status"] == "running":
                continue
            rem = ex.get("remote") or {}
            d = rem.get("remote_dir")
            if not d:
                continue
            tags = [x["tag"] for x in ((ex.get("info") or {}).get("pg") or {}).get("databases", {}).values()] + ["globals"]
            try:
                for t in tags:
                    if detached.probe(ctx.ssh, d, t)["state"] == "running":
                        raise StageError(f"an earlier execution ({ex['id']}) is still dumping on the host; this run waits for the next schedule", "remote_backup_active")
            except CommandError as e:
                raise TransientStageError(f"could not reconcile earlier execution {ex['id']}: {e}") from e
            glr.remove_exec_dir(ctx.ssh, d)
            ExecutionStore(ex["id"], ex["job_id"], ctx.cfg.id, "postgresql_logical").mark("failed" if ex["status"] == "orphaned" else ex["status"], remote_cleaned=True)
            ctx.log("INFO", f"cleaned remote leftovers of finished execution {ex['id']}")

    # ------------------------------------------------------------------------------------------------ generation
    def create_backup(self, ctx: ProviderContext) -> dict[str, Any]:
        app: PostgresLogicalConfig = ctx.app
        pgst = self._state(ctx)
        cid = pgst["cid"]
        pg = self._pg(ctx.ssh, app, cid)
        results: dict[str, Any] = {"generated": [], "failed": []}
        if pgst["globals"]["enabled"] and pgst["globals"]["state"] != "generated":
            self._dump_one(ctx, pg, "globals", None)
        for name in pgst["order"]:
            if self._state(ctx)["databases"][name]["state"] in ("generated", "failed"):  # always the current checkpoint, never a stale copy
                continue
            self._dump_one(ctx, pg, "database", name)
        pgst = self._state(ctx)
        results["generated"] = [n for n, d in pgst["databases"].items() if d["state"] == "generated"]
        results["failed"] = {n: d.get("error") for n, d in pgst["databases"].items() if d["state"] == "failed"}
        if pgst["globals"]["state"] == "failed":
            results["failed"]["globals"] = pgst["globals"].get("error")
        if not results["generated"]:
            first = next(iter(results["failed"].values()), None) or {}
            raise StageError(f"no database could be backed up: {first.get('message', 'see the per-database errors')}", first.get("code", "pg_dump_failed"))
        return results

    def _dump_one(self, ctx: ProviderContext, pg: LogicalPostgres, what: str, name: str | None) -> None:
        app: PostgresLogicalConfig = ctx.app
        pgst = self._state(ctx)
        entry = pgst["globals"] if what == "globals" else pgst["databases"][name or ""]
        tag, fname = entry["tag"], entry["file"]
        output = f"{ctx.remote_dir}/{fname}"
        argv = pg.globals_argv() if what == "globals" else pg.dump_argv(name or "")
        entry.update(state="generating", started_at=entry.get("started_at") or now().isoformat())
        self._save(ctx, pgst)
        ctx.log("INFO", f"dumping {'global objects' if what == 'globals' else repr(name)} (detached, resumable)")
        code, tail = self._ensure(ctx, tag, argv, output, pg, app)
        pgst = self._state(ctx)
        entry = pgst["globals"] if what == "globals" else pgst["databases"][name or ""]
        if code not in (0, detached.EXIT_EMPTY) and sql.classify_failure(tail) == "pg_unavailable":
            entry.update(state="pending")  # transient: this dump is tried again, nothing is marked failed
            self._save(ctx, pgst)
            detached.reset(ctx.ssh, ctx.remote_dir, tag, output)
            raise TransientStageError("PostgreSQL became unavailable during the backup")
        entry["finished_at"] = now().isoformat()
        if code == 0:
            size = self._size(ctx.ssh, output)
            if size <= 0:
                code = detached.EXIT_EMPTY
        if code == 0:
            entry.update(state="generated", dump_bytes=size, error=None)
            ctx.log("INFO", f"{fname}: {size} bytes generated")
        else:
            err_code = "pg_dump_failed" if code == detached.EXIT_EMPTY else sql.classify_failure(tail)
            msg = "the dump is empty" if code == detached.EXIT_EMPTY else redact(tail)[-600:] or f"exit code {code}"
            entry.update(state="failed", error={"code": err_code, "message": msg, "exit_code": code})
            ctx.warn(f"{'global objects' if what == 'globals' else name}: dump failed [{err_code}]: {msg[:300]}")
        self._save(ctx, pgst)

    def _size(self, ssh: SSHClient, path: str) -> int:
        r = ssh.exec_shell(f"stat -c %s {shlex.quote(path)} 2>/dev/null", check=False, timeout=30)
        return int(r.stdout.strip()) if r.ok and r.stdout.strip().isdigit() else 0

    def _ensure(self, ctx: ProviderContext, tag: str, argv: list[str], output: str, pg: LogicalPostgres, app: PostgresLogicalConfig) -> tuple[int, str]:
        """Run (or reconcile) one detached dump. Never starts a second process while one may still be running; returns (exit code, log tail)."""
        ssh, store = ctx.ssh, ctx.store
        needle = next((argv[i + 1] for i, a in enumerate(argv[:-1]) if a in ("--dbname", "--database")), "")  # the quoted conninfo identifies the process in `docker top`
        deadline = app.backup_timeout_seconds
        secret = pg.password if app.auth == "password_file" else None
        launched = False
        waited_for_slot = now()

        def probe() -> dict[str, Any]:
            last: Exception | None = None
            for i in range(5):
                try:
                    st = detached.probe(ssh, ctx.remote_dir, tag)
                    if st["state"] in ("dead", "nostart") and needle:
                        r = ssh.exec(["docker", "top", pg.cid, "-eo", "pid,args"], check=False, timeout=60)
                        if r.ok and any(needle in ln for ln in r.stdout.splitlines()[1:]):
                            return {"state": "running", "orphan_in_container": True}
                    return st
                except CommandError as e:
                    last = e
                    if not e.transient:
                        raise
                    ctx.job.check_cancel()
                    sleep(min(10 * (i + 1), 30))
            raise TransientStageError(f"cannot reach the production host to reconcile {tag}: {last}")

        st = probe()
        while True:
            state = st["state"]
            if state == "running":
                st = self._wait(ctx, tag, probe, deadline, st)
                continue
            if state == "finished":
                code = int(st.get("exit_code", -1))
                if code == detached.EXIT_LOCKED:
                    detached.reset(ssh, ctx.remote_dir, tag)
                    st = {"state": "nostart"}
                    if (now() - waited_for_slot).total_seconds() > deadline:
                        raise StageError("another backup of this PostgreSQL instance holds the dump slot and did not finish in time", "remote_backup_active")
                    sleep(POLL_SECONDS)
                    continue
                return code, detached.tail_log(ssh, ctx.remote_dir, tag, 25)
            if self._size(ssh, output) > 0 and state == "dead":
                ctx.log("INFO", f"{tag}: the dump file is complete although the process left no result: reused")
                return 0, ""
            req = (store.get()["remote"].get(tag) or {}).get("launch_requested_at")
            if state == "nostart" and req:
                age = (now() - datetime.fromisoformat(req)).total_seconds()
                if age < NOSTART_GRACE_SECONDS:
                    ctx.log("INFO", f"{tag}: launch was requested {int(age)}s ago but not confirmed: waiting before deciding")
                    sleep(10)
                    ctx.job.check_cancel()
                    st = probe()
                    continue
            if launched:
                raise RemoteStateUnknown(f"the dump {tag} was started but its state cannot be confirmed; not starting another one")
            if state == "dead":
                ctx.warn(f"an earlier run of {tag} ended without a result: its partial output is removed and the dump is made again")
            detached.reset(ssh, ctx.remote_dir, tag, output)
            rem = dict(store.get()["remote"])
            rem[tag] = {"launch_requested_at": now().isoformat(), "runs": int((rem.get(tag) or {}).get("runs", 0)) + 1}
            store.merge("remote", **rem)
            try:
                res = "locked"
                for slot in range(app.instance_slots):
                    res = detached.launch(ssh, argv, ctx.remote_dir, tag, instance_lock(ctx.cfg.ssh.remote_tmp_dir, pg.cid, slot), output=output, secret_stdin=secret)
                    if res != "locked":
                        break
                    detached.reset(ssh, ctx.remote_dir, tag)
            except CommandError as e:
                if not e.transient:
                    raise
                launched = True
                sleep(10)
                st = probe()
                continue
            if res == "locked":
                if (now() - waited_for_slot).total_seconds() > deadline:
                    raise StageError("another backup of this PostgreSQL instance holds the dump slot and did not finish in time", "remote_backup_active")
                ctx.log("INFO", f"{tag}: another dump of this instance is running; waiting for its slot")
                sleep(POLL_SECONDS)
                st = {"state": "nostart"}
                store.merge("remote", **{**store.get()["remote"], tag: {"runs": 0}})
                continue
            launched = res == "unconfirmed"
            st = probe()
            launched = launched or st["state"] == "nostart"

    def _wait(self, ctx: ProviderContext, tag: str, probe: Any, limit: int, st: dict[str, Any]) -> dict[str, Any]:
        t0 = now()
        while st["state"] == "running":
            ctx.job.check_cancel()
            if (now() - t0).total_seconds() > limit:
                raise StageError(f"{tag} is still running after {limit}s; it was left running and will be reconciled by the next run", "generate_timeout")
            sleep(POLL_SECONDS)
            st = probe()
        return st  # type: ignore[no-any-return]

    def validate_reuse(self, ctx: ProviderContext, stage: str, record: dict[str, Any]) -> bool:
        """A completed generate stage is reused only if every generated dump is still on the host with the recorded size; dumps that vanished are
        marked pending so that ONLY those are generated again."""
        pgst = self._state(ctx)
        if stage == "generate":
            bad = False
            for d in pgst.get("databases", {}).values():
                if d["state"] == "generated" and self._size(ctx.ssh, f"{ctx.remote_dir}/{d['file']}") != d.get("dump_bytes"):
                    d["state"] = "pending"
                    bad = True
            g = pgst.get("globals", {})
            if g.get("state") == "generated" and self._size(ctx.ssh, f"{ctx.remote_dir}/{g['file']}") != g.get("dump_bytes"):
                g["state"] = "pending"
                bad = True
            if bad:
                self._save(ctx, pgst)
            return not bad
        if stage in ("artifacts", "config"):
            arts = [a for a in ctx.store.get()["artifacts"] if (a["kind"] == KIND_INFO) == (stage == "config")]
            return all(self._size(ctx.ssh, f"{a['remote_dir']}/{a['remote_name']}") == a["size"] for a in arts)
        return True

    # ------------------------------------------------------------------------------------------------ artifacts
    def discover_artifacts(self, ctx: ProviderContext) -> list[RemoteArtifact]:
        pgst = self._state(ctx)
        out: list[RemoteArtifact] = []
        items: list[tuple[str, dict[str, Any], str]] = [(n, d, KIND_DUMP) for n, d in pgst["databases"].items() if d["state"] == "generated"]
        if pgst["globals"].get("state") == "generated":
            items.insert(0, ("globals", pgst["globals"], KIND_GLOBALS))
        for name, d, kind in items:
            path = f"{ctx.remote_dir}/{d['file']}"
            size = self._size(ctx.ssh, path)
            if size <= 0:
                raise TransientStageError(f"{d['file']} is missing or empty on the host")
            sha = d.get("sha256") if d.get("sha_size") == size else None
            if not sha:
                sha = detached.sha256(ctx.ssh, path)
                d["sha256"], d["sha_size"] = sha, size
            out.append(RemoteArtifact(d["file"], kind, ctx.remote_dir, d["file"], size, sha, {"database": name if kind == KIND_DUMP else None, "idx": d.get("idx")}))
        self._save(ctx, pgst)
        return out

    def capture_configuration(self, ctx: ProviderContext) -> list[RemoteArtifact]:
        """instance.json: versions, per-database encoding / locale / extensions / owner and role NAMES (no passwords, no connection details)."""
        app: PostgresLogicalConfig = ctx.app
        pgst = self._state(ctx)
        pg = self._pg(ctx.ssh, app, pgst["cid"])
        roles: list[dict[str, Any]] = []
        try:
            for ln in pg.query(app.maintenance_database, sql.ROLES_LIST_SQL).strip().splitlines():
                p = ln.split(sql.SEP)
                if len(p) == 3:
                    roles.append({"name": p[0], "superuser": p[1] == "t", "can_login": p[2] == "t"})
        except CommandError as e:
            ctx.warn(f"role list unavailable: {redact(str(e))[:160]}")
        doc = {
            "schema": 1, "server_version": pgst.get("server_version"), "client_version": pgst.get("client_version"), "format": "custom", "globals": {k: v for k, v in pgst["globals"].items() if k in ("enabled", "state", "role_passwords")},
            "databases": {n: {k: d.get(k) for k in ("owner", "encoding", "collate", "ctype", "extensions", "db_size_bytes", "state")} for n, d in pgst["databases"].items()}, "roles": roles,
            "scope": pgst.get("scope"),
        }  # fmt: skip
        path = f"{ctx.remote_dir}/instance.json"
        ctx.ssh.exec_shell(f"umask 077; cat > {shlex.quote(path)}", stdin=json.dumps(doc, indent=1, sort_keys=True), timeout=60)
        size = self._size(ctx.ssh, path)
        return [RemoteArtifact("instance.json", KIND_INFO, ctx.remote_dir, "instance.json", size, detached.sha256(ctx.ssh, path), {"what": "instance metadata", "sensitive": False})]

    # ------------------------------------------------------------------------------------------------ verification
    def verify(self, ctx: ProviderContext, local: dict[str, Path]) -> VerificationReport:
        app: PostgresLogicalConfig = ctx.app
        pgst = self._state(ctx)
        rep = VerificationReport(structure_ok=True)
        rep.facts["application_checked"] = False
        per: dict[str, Any] = {}
        server_major = int(pgst.get("server_num", 0)) // 10000
        for name, d in pgst["databases"].items():
            if d["state"] != "generated" or d["file"] not in local:
                continue
            path = local[d["file"]]
            if not app.verify_archives:
                rep.checks.append({"name": f"{name}: archive", "ok": True, "detail": "pg_restore --list disabled"})
                continue
            try:
                meta = list_archive(path)
            except CommandError as e:
                rep.failed_artifacts[d["file"]] = f"pg_restore --list failed: {redact(str(e))[:300]}"
                rep.checks.append({"name": f"{name}: archive readable", "ok": False, "detail": rep.failed_artifacts[d["file"]]})
                continue
            problems = []
            if meta.get("dbname") and meta["dbname"] != name:
                problems.append(f"the archive is for database {meta['dbname']!r}, expected {name!r}")
            if server_major and meta.get("server_major") and meta["server_major"] != server_major:
                problems.append(f"dumped from PostgreSQL {meta['server_major']}, expected {server_major}")
            missing_ext = [e for e in app.expected_extensions.get(name, []) if e not in meta.get("extensions", [])]
            if missing_ext:
                problems.append(f"required extension(s) missing from the archive: {', '.join(missing_ext)}")
            per[d["file"]] = {"toc_entries": meta["toc_entries"], "extensions": meta["extensions"], "schemas": meta["schemas"], "tables": len(meta["tables"]), "dumped_by": meta.get("tool"), "server": meta.get("server")}
            d["extensions"] = meta["extensions"]
            rep.checks.append({"name": f"{name}: archive readable", "ok": True, "detail": f"{meta['toc_entries']} TOC entries, PG {meta.get('server')}"})
            if problems:
                rep.failed_artifacts[d["file"]] = "; ".join(problems)
                rep.checks.append({"name": f"{name}: identity and requirements", "ok": False, "detail": rep.failed_artifacts[d["file"]]})
        g = pgst["globals"]
        if g.get("state") == "generated" and g["file"] in local:
            head = local[g["file"]].read_text(errors="replace")[:50000]
            if "CREATE ROLE" not in head and "PostgreSQL database cluster dump" not in head:
                rep.failed_artifacts[g["file"]] = "globals.sql does not look like a pg_dumpall --globals-only file"
            elif not g.get("role_passwords") and re.search(r"PASSWORD\s+'", head):
                rep.failed_artifacts[g["file"]] = "the globals dump contains password hashes although they were not requested"
            rep.checks.append({"name": "globals: content", "ok": g["file"] not in rep.failed_artifacts, "detail": "roles, memberships and tablespaces"})
        rep.facts["per_artifact"] = per
        self._save(ctx, pgst)
        if not any(f.endswith(".dump") and f not in rep.failed_artifacts for f in local):
            rep.structure_ok = False
            rep.failures.append("no database archive passed verification")
        return rep

    # ------------------------------------------------------------------------------------------------ manifest data
    def partial_message(self, ctx: ProviderContext) -> str | None:
        pgst = self._state(ctx)
        failed = ctx.store.get()["info"].get("failed_artifacts") or {}
        bad = [n for n, d in pgst.get("databases", {}).items() if d["state"] == "failed" or d["file"] in failed]
        if pgst.get("globals", {}).get("state") == "failed" or pgst.get("globals", {}).get("file") in failed:
            bad.append("globals")
        if not bad:
            return None
        reasons = []
        for n in bad:
            d = pgst["databases"].get(n) if n != "globals" else pgst["globals"]
            err = (d or {}).get("error") or failed.get((d or {}).get("file", ""), {})
            reasons.append(f"{n}: {(err.get('message') if isinstance(err, dict) else err) or 'failed'}"[:200])
        return f"partial backup: {len(bad)} required component(s) failed ({'; '.join(reasons)})"

    def describe(self, ctx: ProviderContext) -> dict[str, Any]:
        app: PostgresLogicalConfig = ctx.app
        pgst = self._state(ctx)
        info = ctx.store.get()["info"]
        failed = info.get("failed_artifacts") or {}
        facts = (info.get("verification") or {}).get("facts") or {}
        per = facts.get("per_artifact") or {}
        databases = []
        for n, d in pgst.get("databases", {}).items():
            ok = d["state"] == "generated" and d["file"] not in failed
            databases.append({
                "name": n, "artifact": d["file"] if ok else None, "state": "backed_up" if ok else "failed", "error": None if ok else (d.get("error") or failed.get(d["file"])),
                "database_size_bytes": d.get("db_size_bytes"), "artifact_size_bytes": d.get("dump_bytes"), "sha256": d.get("sha256"), "owner": d.get("owner"), "encoding": d.get("encoding"),
                "collate": d.get("collate"), "ctype": d.get("ctype"), "extensions": d.get("extensions", []), "started_at": d.get("started_at"), "finished_at": d.get("finished_at"),
                "toc_entries": (per.get(d["file"]) or {}).get("toc_entries"), "permissions": d.get("permissions"),
            })  # fmt: skip
        g = pgst.get("globals", {})
        gok = g.get("state") == "generated" and g.get("file") not in failed
        scope = pgst.get("scope") or {}
        deps: list[dict[str, Any]] = []
        if scope.get("new_unprotected"):
            deps.append({"id": "unprotected-databases", "name": "Databases not in the backup scope", "coverage": "not_covered", "note": ", ".join(scope["new_unprotected"][:20]) + " exist on the instance but are not approved."})
        if not (g.get("enabled") and gok):
            deps.append({"id": "global-objects", "name": "Global objects (roles, memberships, tablespaces)", "coverage": "not_covered",
                         "note": "Not part of this backup: restoring ownership and permissions needs the roles to be recreated by other means."})  # fmt: skip
        for d in deps:
            if d["id"] in app.acknowledged_dependencies:
                d["acknowledged"] = True
        rec = {
            "name": "PostgreSQL", "version": pgst.get("server_version", "").split(",")[0] if pgst.get("server_version") else None, "edition": None, "deployment_type": app.deployment,
            "container": app.container or app.compose_service, "compose_project": app.compose_project, "client_version": pgst.get("client_version"),
        }  # fmt: skip
        return {
            "application": rec,
            "consistency_class": ConsistencyClass.DATABASE_LOGICAL.value,
            "atomic_snapshot": False,
            "guarantee": GUARANTEE,
            "consistency_extra": {"type": "DATABASE_LOGICAL", "cross_database_atomic": False, "point_in_time_recovery": False},
            "external_dependencies": deps,
            "manifest_extra": {
                "source": {"deployment_type": app.deployment, "compose_project": app.compose_project, "compose_service": app.compose_service, "container": app.container, "infra_resource_key": app.infra_resource_key},
                "postgresql": {"server_version": pgst.get("server_version"), "client_version": pgst.get("client_version"), "backup_format": "custom", "compression": app.compression},
                "databases": databases,
                "global_objects": {"included": gok, "role_passwords": bool(g.get("role_passwords")), "artifact": g.get("file") if gok else None, "state": g.get("state")},
                "scope": scope,
                "limitations": [
                    "Each database is a consistent snapshot of that database only; databases and globals were not captured atomically.",
                    "Logical backup: no point-in-time recovery, no WAL, changes after the snapshot are not included.",
                    "Consistency with application files (media, uploads) is not guaranteed.",
                ],
            },
            "verification_class": None,
            "recovery_requirements": [
                f"Restore into PostgreSQL {pgst.get('server_version', '').split(',')[0] or '(same or newer major version)'} with the extensions listed per database in this manifest.",
                "Recreate the roles first (globals.sql, if included) so that ownership and permissions can be restored; then restore each database with pg_restore.",
                "Restore into an empty database; never into the production database. Application files and configuration are separate backup components.",
            ],
        }

    # ------------------------------------------------------------------------------------------------ cleanup
    def tidy_remote(self, ctx: ProviderContext) -> None:
        from ..gitlab import remote as glr

        pgst = self._state(ctx)
        tags = [d["tag"] for d in pgst.get("databases", {}).values()] + ["globals"]
        for t in tags:
            if detached.probe(ctx.ssh, ctx.remote_dir, t)["state"] == "running":
                return
        glr.remove_exec_dir(ctx.ssh, ctx.remote_dir)
        ctx.store.mark(ctx.store.get()["status"], remote_cleaned=True)

    def cleanup(self, ctx: ProviderContext, *, committed: bool) -> None:
        if not committed:
            return
        from ..gitlab import remote as glr

        glr.remove_exec_dir(ctx.ssh, ctx.remote_dir)
        ctx.store.mark("completed", remote_cleaned=True)

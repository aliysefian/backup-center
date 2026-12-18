"""PostgreSQL logical backup against REAL PostgreSQL containers (BC_DOCKER_TESTS=1, image postgres:16-alpine must be present locally).

Covers the acceptance scenarios: discovery-independent backup of several databases (including names that are hostile to libpq), concurrent
writes while the dump runs, per-database partial failure, interrupted transfer + worker restart without a second pg_dump, authentication
failure, and an isolated restore of every dump into a second throw-away container. Containers use unique names and are removed afterwards."""

from __future__ import annotations

import os
import shlex
import subprocess
import threading
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from backup_center.backup.pipeline import PermanentFailure, TransientFailure
from backup_center.core.config import SourceConfig
from backup_center.core.db import session_scope
from backup_center.models import ApplicationExecution, Snapshot
from backup_center.providers.application import runner as app_runner
from backup_center.providers.proc import CommandError, run
from backup_center.services import jobs as jobsvc
from backup_center.services.sources import upsert_source
from backup_center.verification import manifest as mf
from backup_center.worker.context import JobContext

pytestmark = pytest.mark.skipif(os.environ.get("BC_DOCKER_TESTS") != "1", reason="set BC_DOCKER_TESTS=1 to run the Docker integration tests")
PG = os.environ.get("BC_TEST_PG_IMAGE", "postgres:16-alpine")
EVIL = "host=evil.example.invalid dbname=postgres"  # a database NAME that libpq would treat as connection parameters if passed bare
WEIRD = "we'ird \\ db"


class LocalSSH:
    should_cancel = None

    def exec(self, argv, *, stdin=None, timeout=120, check=True, **kw):
        res = run(list(argv), input_data=stdin, timeout=timeout)
        if check and not res.ok:
            raise CommandError(f"failed (exit {res.returncode}): {res.tail()}", res)
        return res

    def exec_shell(self, script, *, stdin=None, timeout=120, check=True, **kw):
        res = run(["sh", "-c", script], input_data=stdin, timeout=timeout)
        if check and not res.ok:
            raise CommandError(f"failed (exit {res.returncode}): {res.tail()}", res)
        return res

    def check_connection(self):
        return None


def docker(*args: str, stdin: str | None = None, check: bool = True) -> str:
    r = subprocess.run(["docker", *args], input=stdin, capture_output=True, text=True, timeout=180)  # noqa: S603, S607
    if check and r.returncode:
        raise RuntimeError(f"docker {' '.join(args[:4])}: {r.stderr[-400:]}")
    return r.stdout


def psql(container: str, db: str, sql: str, user: str = "sport") -> str:
    from backup_center.providers.application.postgresql.sql import conninfo

    # the test helper must obey the same rule as the provider: a database name is passed as ONE quoted conninfo value, never as a bare -d argument
    return docker("exec", "-i", container, "psql", "-U", user, "-d", conninfo(db), "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql)


def wait_ready(container: str) -> None:
    for _ in range(60):
        if subprocess.run(["docker", "exec", container, "pg_isready", "-U", "sport"], capture_output=True).returncode == 0:  # noqa: S603, S607
            time.sleep(1)  # the official image restarts once after initdb
            if subprocess.run(["docker", "exec", container, "pg_isready", "-U", "sport"], capture_output=True).returncode == 0:  # noqa: S603, S607
                return
        time.sleep(1)
    raise RuntimeError("postgres did not become ready")


@pytest.fixture(scope="module")
def pgc():
    if subprocess.run(["docker", "image", "inspect", PG], capture_output=True).returncode:  # noqa: S603, S607
        pytest.skip(f"image {PG} not present locally (never pulled by the tests)")
    name = f"bcit-pg-{uuid.uuid4().hex[:8]}"
    docker("run", "-d", "--name", name, "-e", "POSTGRES_USER=sport", "-e", "POSTGRES_PASSWORD=s3cret-pw", "-e", "POSTGRES_DB=sport_db", PG)
    try:
        wait_ready(name)
        psql(name, "sport_db", "CREATE EXTENSION hstore; CREATE SCHEMA media; CREATE SEQUENCE media.s START 100;"
                              "CREATE TABLE media.files(id int PRIMARY KEY DEFAULT nextval('media.s'), name text, tags hstore);"
                              "INSERT INTO media.files(name, tags) SELECT 'f' || g, 'k=>v' FROM generate_series(1,200) g;"
                              "CREATE TABLE a(id serial PRIMARY KEY, n int); CREATE TABLE b(id serial PRIMARY KEY, n int);"
                              "SELECT lo_create(424242); CREATE TABLE secure(id int, owner_name text); ALTER TABLE secure ENABLE ROW LEVEL SECURITY;")
        psql(name, "sport_db", "SELECT 1")
        docker("exec", name, "createdb", "-U", "sport", "app_two")
        psql(name, "app_two", "CREATE TABLE t(id int); INSERT INTO t SELECT generate_series(1,50);")
        docker("exec", name, "createdb", "-U", "sport", WEIRD)
        psql(name, WEIRD, "CREATE TABLE w(id int); INSERT INTO w VALUES (7);")
        docker("exec", name, "createdb", "-U", "sport", EVIL)
        psql(name, EVIL, "CREATE TABLE evil(id int); INSERT INTO evil VALUES (666);")
        psql(name, "postgres", "CREATE ROLE appuser LOGIN PASSWORD 'role-pw-123'; CREATE ROLE readers NOLOGIN;")
        # reads every table and sequence, but cannot bypass row-level security: sport_db (which has an RLS table) cannot be backed up completely
        psql(name, "postgres", "CREATE ROLE partial_user LOGIN PASSWORD 'pu-pw'; GRANT pg_read_all_data TO partial_user; GRANT SELECT ON ALL TABLES IN SCHEMA public TO partial_user;")
        yield name
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)  # noqa: S603, S607


@pytest.fixture()
def pgx(env, pgc, tmp_path, monkeypatch):
    from backup_center.core import config

    monkeypatch.setenv("BC_STORAGE_MODE", "filesystem")
    config.reset_settings_cache()
    monkeypatch.setattr(app_runner, "SSHClient", lambda ssh_cfg, should_cancel=None: LocalSSH())
    calls = {"pull": 0, "fail_pulls": 0}

    def local_pull(ssh, remote_dir, names, dest, *, should_cancel=None, on_progress=None, total=None, timeout=None, bwlimit_kbps=None):
        calls["pull"] += 1
        if calls["fail_pulls"] > 0:
            calls["fail_pulls"] -= 1
            raise CommandError("rsync (artifacts) failed (exit 255): connection unexpectedly closed", transient=True)
        dest.mkdir(parents=True, exist_ok=True)
        for n in names:
            subprocess.run(["cp", str(Path(remote_dir) / n), str(dest / n)], check=True)  # noqa: S603, S607

    monkeypatch.setattr(app_runner.rsync, "pull_files", local_pull)
    from backup_center.providers.application.postgresql import provider as pp

    monkeypatch.setattr(pp, "POLL_SECONDS", 1)

    def make(**app) -> SourceConfig:
        base = {"type": "postgresql_logical", "container": pgc, "username": "sport", "databases": ["sport_db", "app_two", WEIRD, EVIL], "stage_retry_attempts": 2, "stage_retry_base_seconds": 1}
        cfg = SourceConfig.model_validate({"id": "pg-main", "name": "PG main", "ssh": {"host": "localhost", "username": "ali", "private_key_path": "/tmp/k", "known_hosts_path": "/tmp/kh", "remote_tmp_dir": str(tmp_path)},  # noqa: S108
                                           "application": {**base, **app}})
        with session_scope() as s:
            upsert_source(s, cfg, "t")
        return cfg

    ip = docker("inspect", "-f", "{{.NetworkSettings.IPAddress}}", pgc).strip()  # pg_hba trusts 127.0.0.1 in the official image: password checks need the container's own address
    return {"make": make, "calls": calls, "tmp": tmp_path, "container": pgc, "ip": ip}


def claim(cfg):
    from backup_center.core.config import get_settings

    with session_scope() as s:
        jid = jobsvc.enqueue(s, cfg.id).id
    assert jobsvc.claim_next("w1") == jid
    return JobContext(jid, "w1", get_settings(), cfg, 1)


def new_attempt(cfg, jid):
    from backup_center.core.config import get_settings

    return JobContext(jid, "w2", get_settings(), cfg, 1)


def restore_into_new_db(container: str, dump: Path, target_db: str) -> None:
    docker("exec", container, "createdb", "-U", "sport", target_db)
    r = subprocess.run(["docker", "exec", "-i", container, "pg_restore", "-U", "sport", "-d", target_db, "--exit-on-error", "--no-owner"], input=dump.read_bytes(), capture_output=True)  # noqa: S603, S607
    assert r.returncode == 0, r.stderr.decode()[-500:]


def snapshot_dir(snap: Snapshot) -> Path:
    from backup_center.core.config import get_settings

    return get_settings().verified_dir / snap.verified_path


def test_backup_of_several_databases_runs_online_and_every_dump_restores(pgx, pgc):
    cfg = pgx["make"]()
    # concurrent application writes while the backup runs: each transaction writes one row to a AND b
    stop = threading.Event()

    def writer():
        while not stop.is_set():
            subprocess.run(["docker", "exec", "-i", pgc, "psql", "-U", "sport", "-d", "sport_db", "-X", "-c", "BEGIN; INSERT INTO a(n) VALUES (1); INSERT INTO b(n) VALUES (1); COMMIT;"], capture_output=True)  # noqa: S603, S607
            time.sleep(0.05)

    t = threading.Thread(target=writer)
    t.start()
    try:
        ctx = claim(cfg)
        final = app_runner.execute_application_backup(ctx)
    finally:
        stop.set()
        t.join()
    assert final in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
    with session_scope() as s:
        snap = s.scalar(select(Snapshot).where(Snapshot.job_id == ctx.job_id))
        assert snap.consistency_class == "DATABASE_LOGICAL" and snap.verification_class == "STRUCTURE_VERIFIED" and snap.application["provider"] == "postgresql_logical"
        ex = s.get(ApplicationExecution, ctx.job_id)
        runs = {k: v["runs"] for k, v in ex.remote.items() if isinstance(v, dict) and "runs" in v}
        assert set(runs) >= {"globals", "db001", "db002", "db003", "db004"} and set(runs.values()) == {1}  # every pg_dump started exactly once
    d = snapshot_dir(snap)
    data, ok = mf.load_and_verify(d)
    assert ok and data["provider"] == "postgresql_logical" and data["consistency"]["type"] == "DATABASE_LOGICAL" and data["consistency"]["cross_database_atomic"] is False
    assert data["consistency"]["point_in_time_recovery"] is False and data["postgresql"]["backup_format"] == "custom" and data["postgresql"]["server_version"].startswith("PostgreSQL 16")
    names = {x["name"]: x for x in data["databases"]}
    assert set(names) == {"sport_db", "app_two", WEIRD, EVIL}
    assert all(x["state"] == "backed_up" and x["sha256"] and x["artifact_size_bytes"] for x in names.values()), {n: (x["state"], x["error"]) for n, x in names.items()}
    assert "hstore" in names["sport_db"]["extensions"] and names["sport_db"]["encoding"] == "UTF8" and data["global_objects"]["included"] is True
    assert "s3cret-pw" not in str(data) and "role-pw-123" not in str(data)
    files = {Path(f["path"]).name for f in data["files"]}
    assert "globals.sql" in files and "instance.json" in files and sum(1 for f in files if f.endswith(".dump")) == 4
    # globals: roles and memberships, NO password hashes by default
    g = (d / "postgresql" / "globals.sql") if (d / "postgresql").exists() else None
    from backup_center.core.config import get_settings

    # restic is not used in filesystem mode: the payload sits in the verified directory
    payload = d / "postgresql"
    assert payload.is_dir()
    gtxt = (payload / "globals.sql").read_text()
    assert "CREATE ROLE appuser" in gtxt and "role-pw-123" not in gtxt and "SCRAM-SHA-256" not in gtxt
    assert g is not None and get_settings() is not None
    # every dump restores into a fresh database of a second throw-away instance, and the data is consistent
    second = f"bcit-restore-{uuid.uuid4().hex[:6]}"
    docker("run", "-d", "--name", second, "-e", "POSTGRES_USER=sport", "-e", "POSTGRES_PASSWORD=x", PG)
    try:
        wait_ready(second)
        dumps = {x["name"]: payload / x["artifact"] for x in data["databases"]}
        # recovery order documented for operators: global objects (roles) first, then every database
        subprocess.run(["docker", "exec", "-i", second, "psql", "-U", "sport", "-d", "postgres", "-X"], input=(payload / "globals.sql").read_bytes(), capture_output=True)  # noqa: S603, S607
        assert "appuser" in psql(second, "postgres", "SELECT rolname FROM pg_roles")
        restore_into_new_db(second, dumps["sport_db"], "r_sport")
        assert psql(second, "r_sport", "SELECT count(*) FROM media.files").strip() == "200"
        assert psql(second, "r_sport", "SELECT last_value FROM media.s").strip() == "299"  # sequence state travels with the dump
        assert psql(second, "r_sport", "SELECT count(*) FROM pg_largeobject_metadata WHERE oid = 424242").strip() == "1"
        # a consistent snapshot: both tables written in one transaction have the same row count, although writes continued during the dump
        a, b = (int(psql(second, "r_sport", f"SELECT count(*) FROM {t}").strip()) for t in ("a", "b"))
        assert a == b and a > 0
        restore_into_new_db(second, dumps["app_two"], "r_two")
        assert psql(second, "r_two", "SELECT count(*) FROM t").strip() == "50"
        restore_into_new_db(second, dumps[WEIRD], "r_weird")
        assert psql(second, "r_weird", "SELECT id FROM w").strip() == "7"
        restore_into_new_db(second, dumps[EVIL], "r_evil")
        assert psql(second, "r_evil", "SELECT id FROM evil").strip() == "666"  # the hostile name was addressed as data, not as connection parameters
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", second], capture_output=True)  # noqa: S603, S607
    # production was only read: no extra objects, same databases
    assert psql(pgc, "postgres", "SELECT count(*) FROM pg_database WHERE NOT datistemplate").strip() == "5"


def test_interrupted_transfer_then_worker_restart_reuses_the_dumps(pgx, pgc):
    """Critical scenario B: pg_dump runs once per database, the transfer fails, the worker restarts, the execution resumes."""
    cfg = pgx["make"](databases=["sport_db", "app_two"])
    pgx["calls"]["fail_pulls"] = 20
    ctx = claim(cfg)
    with pytest.raises(TransientFailure):
        app_runner.execute_application_backup(ctx)
    with session_scope() as s:
        ex = s.get(ApplicationExecution, ctx.job_id)
        assert ex.stages["generate"]["status"] == "completed" and ex.stages["transfer"]["status"] == "failed" and ex.status == "running"
        first_runs = {k: v["runs"] for k, v in ex.remote.items() if isinstance(v, dict) and "runs" in v}
    assert set(first_runs.values()) == {1}
    pgx["calls"]["fail_pulls"] = 0
    app_runner.execute_application_backup(new_attempt(cfg, ctx.job_id))  # new worker, same job
    with session_scope() as s:
        ex = s.get(ApplicationExecution, ctx.job_id)
        assert {k: v["runs"] for k, v in ex.remote.items() if isinstance(v, dict) and "runs" in v} == first_runs  # no pg_dump was started again
        assert ex.stages["generate"]["reused"] is True and ex.stages["transfer"]["status"] == "completed"
        assert s.scalar(select(Snapshot).where(Snapshot.job_id == ctx.job_id)) is not None


def test_missing_permissions_give_an_explicit_partial_backup(pgx, pgc):
    """sport_db has a row-level-security table the role cannot bypass: that database is NOT silently dumped without rows. app_two is backed up,
    the snapshot is stored and flagged partial, and the run is reported as failed."""
    pw = pgx["tmp"] / "pw"
    pw.write_text("pu-pw")
    cfg = pgx["make"](databases=["sport_db", "app_two"], username="partial_user", auth="password_file", host=pgx["ip"], password_file=str(pw), globals_enabled=False)
    ctx = claim(cfg)
    with pytest.raises(PermanentFailure) as e:
        app_runner.execute_application_backup(ctx)
    assert e.value.code == "partial_backup" and "sport_db" in str(e.value) and "row-level security" in str(e.value) and "pu-pw" not in str(e.value)
    assert e.value.notified is True
    with session_scope() as s:
        snap = s.scalar(select(Snapshot).where(Snapshot.job_id == ctx.job_id))
        assert snap is not None and snap.application["partial"] is True and snap.status == "verified_with_warnings"
        data, ok = mf.load_and_verify(snapshot_dir(snap))
    states = {d["name"]: d["state"] for d in data["databases"]}
    assert ok and states == {"sport_db": "failed", "app_two": "backed_up"} and data["partial"]["failed"] == {} or data["partial"]["message"].startswith("partial backup")
    assert next(d for d in data["databases"] if d["name"] == "sport_db")["error"]["code"] == "pg_insufficient_permissions"


def test_wrong_password_is_reported_as_authentication_failure(pgx, pgc):
    pw = pgx["tmp"] / "pw2"
    pw.write_text("definitely-wrong")
    cfg = pgx["make"](databases=["sport_db"], auth="password_file", host=pgx["ip"], password_file=str(pw))
    ctx = claim(cfg)
    with pytest.raises(PermanentFailure) as e:
        app_runner.execute_application_backup(ctx)
    assert e.value.code == "preflight_source" and "pg_auth_failed" in str(e.value) and "definitely-wrong" not in str(e.value)
    with session_scope() as s:
        assert s.scalar(select(Snapshot).where(Snapshot.job_id == ctx.job_id)) is None


def test_password_authentication_works_and_the_password_never_reaches_argv(pgx, pgc, monkeypatch):
    pw = pgx["tmp"] / "pw3"
    pw.write_text("s3cret-pw")
    seen: list[str] = []
    real = LocalSSH.exec_shell

    def spy(self, script, **kw):
        seen.append(script)
        return real(self, script, **kw)

    monkeypatch.setattr(LocalSSH, "exec_shell", spy)
    cfg = pgx["make"](databases=["app_two"], auth="password_file", host=pgx["ip"], password_file=str(pw))
    ctx = claim(cfg)
    assert app_runner.execute_application_backup(ctx) in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
    assert not any("s3cret-pw" in x for x in seen)  # delivered on stdin, never in a command line


def test_unapproved_new_database_is_reported_not_backed_up(pgx, pgc):
    cfg = pgx["make"](databases=["sport_db"])
    ctx = claim(cfg)
    app_runner.execute_application_backup(ctx)
    with session_scope() as s:
        snap = s.scalar(select(Snapshot).where(Snapshot.job_id == ctx.job_id))
        data, _ = mf.load_and_verify(snapshot_dir(snap))
    assert [d["name"] for d in data["databases"]] == ["sport_db"]
    assert set(data["scope"]["new_unprotected"]) >= {"app_two", WEIRD, EVIL, "postgres"}
    assert any(d["id"] == "unprotected-databases" for d in data["external_dependencies"])
    assert shlex.quote("x")  # keep shlex used


def test_database_discovery_confirms_the_instance_and_flags_unprotected_databases(pgx, pgc, monkeypatch):
    """Only a successful catalog query makes an instance `confirmed`; databases land in the inventory with sizes, owners and backup readiness."""
    from backup_center.models import InfraResource
    from backup_center.services import infrastructure as infra
    from backup_center.worker import kinds

    monkeypatch.setattr(kinds, "SSHClient", lambda ssh_cfg, should_cancel=None: LocalSSH())
    cfg = pgx["make"](databases=["sport_db"], infra_resource_key="pg/sport/postgres/1")
    with session_scope() as s:
        infra.ensure_server(s, "srv", "Server", cfg.id)
        jid = jobsvc.enqueue(s, cfg.id, kind="app_discovery").id
    jobsvc.claim_next("w")
    from backup_center.core.config import get_settings

    assert kinds.run_app_discovery(JobContext(jid, "w", get_settings(), cfg, 1)) == "COMPLETED"
    with session_scope() as s:
        inst = s.scalars(select(InfraResource).where(InfraResource.key == "pg/sport/postgres/1")).one()
        assert infra.pg_section(inst)["status"] == "confirmed" and infra.pg_section(inst)["server_version"].startswith("PostgreSQL 16")
        dbs = {r.name: r for r in s.scalars(select(InfraResource).where(InfraResource.kind == "pg_database"))}
        assert {"sport_db", "app_two", WEIRD, EVIL, "postgres"} <= set(dbs)
        sport = infra.pg_section(dbs["sport_db"])
        assert sport["owner"] == "sport" and sport["size_bytes"] > 0 and "hstore" in sport["extensions"] and sport["backup_ready"] is True and sport["large_objects"] >= 1
        assert infra.pg_section(dbs["app_two"])["backup_ready"] is True
    # a failed query never confirms anything
    pw = pgx["tmp"] / "bad"
    pw.write_text("wrong")
    bad = pgx["make"](databases=["sport_db"], auth="password_file", host=pgx["ip"], password_file=str(pw), infra_resource_key="pg/other/db/1")
    with session_scope() as s:
        jid = jobsvc.enqueue(s, bad.id, kind="app_discovery").id
    jobsvc.claim_next("w")
    with pytest.raises(CommandError):
        kinds.run_app_discovery(JobContext(jid, "w", get_settings(), bad, 1))
    with session_scope() as s:
        assert s.scalars(select(InfraResource).where(InfraResource.key == "pg/other/db/1")).first() is None


@pytest.fixture()
def restore_db(pgx, tmp_path, monkeypatch):
    """A disposable PostgreSQL standing in for the isolated `restore-db` Compose service (127.0.0.1 only, removed afterwards)."""
    from backup_center.core import config

    name = f"bcit-rdb-{uuid.uuid4().hex[:6]}"
    docker("run", "-d", "--name", name, "-e", "POSTGRES_USER=restore_admin", "-e", "POSTGRES_PASSWORD=rdb-pw", "-p", "127.0.0.1::5432", PG)
    try:
        for _ in range(60):
            if subprocess.run(["docker", "exec", name, "pg_isready", "-U", "restore_admin"], capture_output=True).returncode == 0:  # noqa: S603, S607
                break
            time.sleep(1)
        time.sleep(2)
        port = docker("port", name, "5432/tcp").strip().split(":")[-1]
        pwf = tmp_path / "rdb_pw"
        pwf.write_text("rdb-pw")
        monkeypatch.setenv("BC_RESTORE_DB_HOST", "127.0.0.1")
        monkeypatch.setenv("BC_RESTORE_DB_PORT", port)
        monkeypatch.setenv("BC_RESTORE_DB_PASSWORD_FILE", str(pwf))
        config.reset_settings_cache()
        yield name
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)  # noqa: S603, S607


def _backup(pgx, **app):
    cfg = pgx["make"](**app)
    ctx = claim(cfg)
    app_runner.execute_application_backup(ctx)
    with session_scope() as s:
        jobsvc.transition(s, s.get(__import__("backup_center.models", fromlist=["Job"]).Job, ctx.job_id), "COMPLETED", "done")
        return cfg, s.scalar(select(Snapshot.id).where(Snapshot.job_id == ctx.job_id))


def test_isolated_restore_verification_marks_restore_verified_but_not_globals(pgx, pgc, restore_db):
    from backup_center.core.config import get_settings
    from backup_center.models import Verification
    from backup_center.worker import kinds

    cfg, sid = _backup(pgx, databases=["sport_db", "app_two", WEIRD])
    with session_scope() as s:
        jid = jobsvc.enqueue(s, cfg.id, kind="app_restore_test", params={"snapshot_id": sid}).id
    jobsvc.claim_next("w")
    assert kinds.run_app_restore_test(JobContext(jid, "w", get_settings(), cfg, 1)) == "COMPLETED"
    with session_scope() as s:
        snap = s.get(Snapshot, sid)
        assert snap.verification_class == "RESTORE_VERIFIED" and snap.verification["restore_scope"] == "databases"
        v = s.scalars(select(Verification).where(Verification.snapshot_id == sid, Verification.kind == "app_restore_test")).one()
        assert v.status == "passed" and v.details["global_objects_restored"] is False and v.details["complete"] is True
        assert sorted(v.details["restored_databases"]) == sorted(["sport_db", "app_two", WEIRD]) and "Roles, ownership" in v.details["note"]
        r = next(x for x in v.details["results"] if x["database"] == "sport_db")
        assert r["status"] == "passed" and r["table_count"] >= 4
    # nothing is left behind in the isolated instance: the temporary databases were dropped
    assert psql_as(restore_db, "SELECT count(*) FROM pg_database WHERE datname LIKE 'rt_%'").strip() == "0"
    # the readiness report says what is and is not proven
    from backup_center.services import application as appsvc

    with session_scope() as s:
        rep = appsvc.recovery_readiness(s, get_settings(), s.get(Snapshot, sid))
    names = {c["name"]: c for c in rep["checks"]}
    assert names["restore verification (level 4)"]["ok"] is True and names["point-in-time recovery"]["ok"] is False
    assert any("globals.sql" in c for step in rep["instructions"] for c in step["commands"]) and any("pg_restore" in c for step in rep["instructions"] for c in step["commands"])


def psql_as(container: str, sql: str) -> str:
    return docker("exec", container, "psql", "-U", "restore_admin", "-d", "postgres", "-X", "-A", "-t", "-c", sql)


def test_a_corrupt_dump_fails_restore_verification_and_is_recorded(pgx, pgc, restore_db):
    from backup_center.core.config import get_settings
    from backup_center.worker import kinds

    cfg, sid = _backup(pgx, databases=["app_two"])
    with session_scope() as s:
        snap = s.get(Snapshot, sid)
        d = snapshot_dir(snap) / "postgresql"
    dump = next(d.glob("*.dump"))
    dump.write_bytes(dump.read_bytes()[: dump.stat().st_size // 2])  # tampered / truncated artifact in storage
    with session_scope() as s:
        jid = jobsvc.enqueue(s, cfg.id, kind="app_restore_test", params={"snapshot_id": sid}).id
    jobsvc.claim_next("w")
    from backup_center.backup.pipeline import IntegrityFailure

    with pytest.raises(IntegrityFailure) as e:
        kinds.run_app_restore_test(JobContext(jid, "w", get_settings(), cfg, 1))
    assert e.value.code == "restore_failed" and "checksum mismatch" in str(e.value)
    with session_scope() as s:
        assert s.get(Snapshot, sid).verification_class == "VERIFICATION_FAILED"


def test_restore_verification_without_the_isolated_instance_says_it_was_not_performed(pgx, pgc, monkeypatch):
    from backup_center.core import config
    from backup_center.core.config import get_settings
    from backup_center.worker import kinds

    monkeypatch.setenv("BC_RESTORE_DB_HOST", "127.0.0.1")
    monkeypatch.setenv("BC_RESTORE_DB_PORT", "1")  # nothing listens
    config.reset_settings_cache()
    cfg, sid = _backup(pgx, databases=["app_two"])
    with session_scope() as s:
        jid = jobsvc.enqueue(s, cfg.id, kind="app_restore_test", params={"snapshot_id": sid}).id
    jobsvc.claim_next("w")
    with pytest.raises(PermanentFailure) as e:
        kinds.run_app_restore_test(JobContext(jid, "w", get_settings(), cfg, 1))
    assert e.value.code == "restore_db_unreachable" and "NOT performed" in str(e.value)
    with session_scope() as s:
        assert s.get(Snapshot, sid).verification_class == "STRUCTURE_VERIFIED"  # unchanged: nothing was claimed

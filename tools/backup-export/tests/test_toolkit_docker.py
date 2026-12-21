"""Toolkit against REAL containers (BC_DOCKER_TESTS=1; postgres:16-alpine and alpine must exist locally). Two 'Compose projects' (labelled containers),
several databases including hostile names, password authentication, concurrent writes during the dump, and a GitLab stand-in."""

from __future__ import annotations

import json
import os
import subprocess
import tarfile
import threading
import time
import uuid

import pytest
import yaml
from bexport import config, runner
from bexport.util import ExportError

pytestmark = pytest.mark.skipif(os.environ.get("BC_DOCKER_TESTS") != "1", reason="set BC_DOCKER_TESTS=1")
PG = os.environ.get("BC_TEST_PG_IMAGE", "postgres:16-alpine")
EVIL = "host=evil.example.invalid dbname=postgres"
WEIRD = "we'ird \\ db"


def docker(*a: str, check: bool = True, stdin: str | None = None) -> str:
    r = subprocess.run(["docker", *a], capture_output=True, text=True, input=stdin, timeout=180)
    if check and r.returncode:
        raise RuntimeError(f"docker {' '.join(a[:3])}: {r.stderr[-300:]}")
    return r.stdout


def conninfo(db: str) -> str:
    return "dbname='" + db.replace("\\", "\\\\").replace("'", "\\'") + "'"


def psql(ct: str, db: str, sql: str, user: str = "sport") -> str:
    return docker("exec", "-i", ct, "psql", "-U", user, "-d", conninfo(db), "-X", "-A", "-t", "-v", "ON_ERROR_STOP=1", "-c", sql)


def ready(ct: str) -> None:
    for _ in range(90):
        if subprocess.run(["docker", "exec", ct, "pg_isready", "-U", "sport"], capture_output=True).returncode == 0:
            time.sleep(1)
            if subprocess.run(["docker", "exec", ct, "pg_isready", "-U", "sport"], capture_output=True).returncode == 0:
                return
        time.sleep(1)
    raise RuntimeError("postgres not ready")


def start_pg(project: str, service: str, user: str, pw: str, db: str) -> str:
    name = f"bxit-{project}-{uuid.uuid4().hex[:6]}"
    docker("run", "-d", "--name", name, "--label", f"com.docker.compose.project={project}", "--label", f"com.docker.compose.service={service}",
           "-e", f"POSTGRES_USER={user}", "-e", f"POSTGRES_PASSWORD={pw}", "-e", f"POSTGRES_DB={db}", "-e", "POSTGRES_HOST_AUTH_METHOD=scram-sha-256", "-e", "POSTGRES_INITDB_ARGS=--auth-host=scram-sha-256", PG)  # fmt: skip
    return name


@pytest.fixture(scope="module")
def stack():
    if subprocess.run(["docker", "image", "inspect", PG], capture_output=True).returncode:
        pytest.skip(f"image {PG} not present")
    a = start_pg("sport-production", "postgres", "sport", "pw-sport-1", "sport_db")
    b = start_pg("task-manager", "postgres", "sport", "pw-tasks-1", "tasks")
    try:
        ready(a), ready(b)
        psql(a, "sport_db", "CREATE TABLE t(id int, v text); INSERT INTO t SELECT g, 'row'||g FROM generate_series(1,500) g;")
        docker("exec", a, "createdb", "-U", "sport", "second")
        docker("exec", a, "createdb", "-U", "sport", "emptydb")  # a real database without any object is a valid backup
        psql(a, "second", "CREATE TABLE s(id int); INSERT INTO s SELECT generate_series(1,50);")
        docker("exec", a, "createdb", "-U", "sport", WEIRD)
        psql(a, WEIRD, "CREATE TABLE w(id int); INSERT INTO w VALUES (7);")
        docker("exec", a, "createdb", "-U", "sport", EVIL)
        psql(a, EVIL, "CREATE TABLE evil(id int); INSERT INTO evil VALUES (666);")
        psql(a, "postgres", "CREATE ROLE appuser LOGIN PASSWORD 'role-pw-123';")
        psql(b, "tasks", "CREATE TABLE tasks(id serial, title text); INSERT INTO tasks(title) SELECT 'task'||g FROM generate_series(1,100) g;")
        yield {"a": a, "b": b}
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", a, b], capture_output=True)


@pytest.fixture()
def cfgdir(tmp_path, stack, monkeypatch):
    cred = tmp_path / "cred"
    cred.mkdir(mode=0o700)
    for ref, pw in (("sport-backup", "pw-sport-1"), ("tasks-backup", "pw-tasks-1")):
        (cred / ref).write_text(pw + "\n")
        (cred / ref).chmod(0o600)
    argv_log = tmp_path / "docker-argv.log"
    wrapper = tmp_path / "docker-wrapper"
    wrapper.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> {argv_log}\nexec docker "$@"\n')
    wrapper.chmod(0o755)
    monkeypatch.setattr("bexport.docker.DOCKER", str(wrapper))
    raw = {
        "version": 1, "server_id": "prod-1",
        "export": {"directory": str(tmp_path / "sftp-root" / "exports"), "staging_directory": str(tmp_path / "staging"), "state_directory": str(tmp_path / "state"), "credentials_directory": str(cred)},
        "postgresql": {"instances": [
            {"id": "sport-db", "deployment": "docker-compose", "project": "sport-production", "service": "postgres", "username": "sport", "databases": ["sport_db", "second", "emptydb", WEIRD, EVIL], "globals_backup": True, "credential_ref": "sport-backup"},
            {"id": "task-db", "deployment": "docker-compose", "project": "task-manager", "service": "postgres", "username": "sport", "databases": ["tasks"], "globals_backup": False, "credential_ref": "tasks-backup"},
        ]},
    }  # fmt: skip
    return config.parse(raw), tmp_path, argv_log, raw


def test_scenario_a_two_compose_projects_many_databases_applications_stay_online(cfgdir, stack):
    cfg, tmp, argv_log, _ = cfgdir
    stop = threading.Event()
    writes = {"n": 0}

    def writer():  # the application keeps writing while the dumps run
        while not stop.is_set():
            psql(stack["a"], "sport_db", "INSERT INTO t VALUES (100000, 'live')")
            writes["n"] += 1
            time.sleep(0.05)

    th = threading.Thread(target=writer)
    th.start()
    try:
        e1 = runner.run_source(cfg, "sport-db", wait_for_slot=60)
        e2 = runner.run_source(cfg, "task-db", wait_for_slot=60)
    finally:
        stop.set()
        th.join()
    assert writes["n"] > 0 and psql(stack["a"], "sport_db", "select 1").strip() == "1"  # still online and writable
    d1 = cfg.export_dir / "postgresql" / "sport-db" / e1
    m = json.loads((d1 / "manifest.json").read_text())
    assert m["status"] == "completed" and m["provider"] == "postgresql_logical" and m["consistency"]["type"] == "DATABASE_LOGICAL" and m["consistency"]["cross_database_atomic"] is False
    names = {a["name"]: a for a in m["artifacts"]}
    assert {"sport_db.dump", "second.dump", "emptydb.dump", "globals.sql"} <= set(names) and len(names) == 6  # hostile names get neutral file names
    assert not any("evil" in n or "'" in n or " " in n for n in names)
    assert sorted(x["name"] for x in m["metadata"]["databases"]) == sorted(["sport_db", "second", "emptydb", WEIRD, EVIL])
    assert m["metadata"]["postgresql_version"].startswith("16") and m["verification"]["restore_tested"] is False
    assert (cfg.export_dir / "postgresql" / "task-db" / e2 / "tasks.dump").stat().st_size > 0
    # standard tools verify the export: sha256sum -c
    assert subprocess.run(["sha256sum", "-c", "checksums.sha256"], cwd=d1, capture_output=True).returncode == 0
    # the globals file has no role password hashes by default
    assert "role-pw-123" not in (d1 / "globals.sql").read_text() and "appuser" in (d1 / "globals.sql").read_text()
    # the password never appeared in any docker argv
    log = argv_log.read_text()
    assert "pw-sport-1" not in log and "pw-tasks-1" not in log and "PGPASSWORD" in log and "PGPASSWORD=" not in log
    # restore every dump into a throw-away container and compare data
    r = start_pg("restore-target", "pg", "sport", "x", "scratch")
    try:
        ready(r)
        for n, db in (("sport_db.dump", "sport_db"), ("second.dump", "second")):
            docker("exec", r, "createdb", "-U", "sport", db)
            subprocess.run(f"docker exec -i {r} pg_restore -U sport -d {db} --no-owner --exit-on-error < {d1 / n}", shell=True, check=True, capture_output=True)
        assert int(psql(r, "second", "select count(*) from s")) == 50 and int(psql(r, "sport_db", "select count(*) from t")) >= 500
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", r], capture_output=True)
    assert not list(cfg.staging_dir.iterdir())  # private staging is empty after publication


def tcp(raw, stack):
    """The official image trusts the local socket; password authentication is only exercised over TCP (the container's own address)."""
    ip = docker("inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}", stack["b"]).strip()
    raw["postgresql"]["instances"][1].update(host=ip, port=5432)
    return config.parse(raw)


def test_password_authentication_over_tcp_works_with_the_right_password(cfgdir, stack):
    cfg, tmp, argv_log, raw = cfgdir
    cfg = tcp(raw, stack)
    eid = runner.run_source(cfg, "task-db", wait_for_slot=30)
    assert (cfg.export_dir / "postgresql" / "task-db" / eid / "tasks.dump").stat().st_size > 0
    assert "pw-tasks-1" not in argv_log.read_text()


def test_wrong_password_publishes_nothing_and_reports_a_safe_category(cfgdir, stack):
    cfg, tmp, _, raw = cfgdir
    cfg = tcp(raw, stack)
    (cfg.credentials_dir / "tasks-backup").write_text("WRONG-PASSWORD\n")
    with pytest.raises(ExportError) as e:
        runner.run_source(cfg, "task-db", wait_for_slot=30)
    assert e.value.category == "pg_auth_failed"
    assert not (cfg.export_dir / "postgresql" / "task-db").exists() or not list((cfg.export_dir / "postgresql" / "task-db").glob("*"))
    assert not list(cfg.staging_dir.iterdir())
    from bexport import state

    assert "WRONG-PASSWORD" not in json.dumps(state.load(cfg.state_dir, "task-db"))


def test_a_missing_database_fails_the_whole_export_instead_of_publishing_a_partial_one(cfgdir):
    cfg, tmp, _, raw = cfgdir
    raw["postgresql"]["instances"][1]["databases"] = ["tasks", "does_not_exist"]
    cfg = config.parse(raw)
    with pytest.raises(ExportError) as e:
        runner.run_source(cfg, "task-db", wait_for_slot=30)
    assert e.value.category == "pg_database_missing"
    assert not (cfg.export_dir / "postgresql" / "task-db").exists() or not list((cfg.export_dir / "postgresql" / "task-db").glob("*"))


def test_unsafe_credential_files_are_refused(cfgdir):
    cfg, tmp, _, _ = cfgdir
    (cfg.credentials_dir / "sport-backup").chmod(0o644)
    with pytest.raises(ExportError) as e:
        runner.run_source(cfg, "sport-db", wait_for_slot=30)
    assert e.value.category == "credential_unsafe"
    (cfg.credentials_dir / "sport-backup").chmod(0o600)
    (cfg.credentials_dir / "link").symlink_to("sport-backup")
    cfg.postgresql[0].credential_ref = "link"
    with pytest.raises(ExportError) as e2:
        runner.run_source(cfg, "sport-db", wait_for_slot=30)
    assert e2.value.category == "credential_unsafe"


def test_a_container_that_does_not_exist_is_a_clean_failure(cfgdir):
    cfg, tmp, _, raw = cfgdir
    raw["postgresql"]["instances"][1].update(project="nope-project")
    with pytest.raises(ExportError) as e:
        runner.run_source(config.parse(raw), "task-db", wait_for_slot=30)
    assert e.value.category == "container_not_running"


GITLAB_STUB = r"""#!/bin/sh
# stand-in for gitlab-backup: writes an archive named after BACKUP=<id> like the real tool does
for a in "$@"; do case "$a" in BACKUP=*) ID="${a#BACKUP=}";; esac; done
mkdir -p /var/opt/gitlab/backups /tmp/w && cd /tmp/w && echo "gitlab_version: 17.5.2" > backup_information.yml && echo repo > repositories
tar -cf /var/opt/gitlab/backups/${ID}_gitlab_backup.tar backup_information.yml repositories
"""


@pytest.fixture()
def gitlab_stub(tmp_path):
    if subprocess.run(["docker", "image", "inspect", "alpine"], capture_output=True).returncode:
        pytest.skip("alpine not present")
    name = f"bxit-gitlab-{uuid.uuid4().hex[:6]}"
    docker("run", "-d", "--name", name, "--label", "com.docker.compose.project=gitlab", "--label", "com.docker.compose.service=gitlab", "alpine", "sleep", "600")
    try:
        docker("exec", "-i", name, "sh", "-c", "cat > /usr/local/bin/gitlab-backup && chmod +x /usr/local/bin/gitlab-backup", stdin=GITLAB_STUB)
        docker("exec", name, "sh", "-c", "mkdir -p /etc/gitlab /var/opt/gitlab/backups /opt/gitlab && echo 'external_url x' > /etc/gitlab/gitlab.rb && echo '{\"s\":1}' > /etc/gitlab/gitlab-secrets.json "
                                         "&& echo 'gitlab-ee 17.5.2' > /opt/gitlab/version-manifest.txt && mkdir -p /opt/gitlab/embedded/service/gitlab-rails && echo 17.5.2-ee > /opt/gitlab/embedded/service/gitlab-rails/VERSION "
                                         "&& echo OLD > /var/opt/gitlab/backups/1111111111_2020_01_01_old_gitlab_backup.tar")
        yield name
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)


def test_gitlab_export_uses_the_archive_of_this_run_only_and_handles_secrets_by_policy(cfgdir, gitlab_stub):
    cfg, tmp, _, raw = cfgdir
    raw["gitlab"] = {"instances": [{"id": "gitlab-production", "deployment": "docker-compose", "project": "gitlab", "service": "gitlab", "config_files": ["/etc/gitlab/gitlab.rb"]}]}
    cfg = config.parse(raw)
    eid = runner.run_source(cfg, "gitlab-production", wait_for_slot=30)
    d = cfg.export_dir / "gitlab" / "gitlab-production" / eid
    m = json.loads((d / "manifest.json").read_text())
    assert {a["name"] for a in m["artifacts"]} == {"gitlab-backup.tar", "gitlab-config.tar"} and m["consistency"]["type"] == "APPLICATION_NATIVE"
    assert m["metadata"]["gitlab_version"] == "17.5.2" and m["metadata"]["edition"] == "ee"
    members = tarfile.open(d / "gitlab-backup.tar").getnames()
    assert "backup_information.yml" in members and b"OLD" not in (d / "gitlab-backup.tar").read_bytes()  # the older archive was never picked up
    cfgnames = tarfile.open(d / "gitlab-config.tar").getnames()
    assert "etc/gitlab/gitlab.rb" in cfgnames and "etc/gitlab/gitlab-secrets.json" not in cfgnames
    assert any("secrets.json is NOT included" in w for w in m["warnings"])
    assert not [a for a in m["artifacts"] if a["sensitive"]]
    left = docker("exec", gitlab_stub, "ls", "/var/opt/gitlab/backups")
    assert eid not in left and "old_gitlab_backup" in left  # only this run's archive was removed from the container
    raw["gitlab"]["instances"][0]["include_secrets"] = True
    cfg2 = config.parse(raw)
    e2 = runner.run_source(cfg2, "gitlab-production", wait_for_slot=30)
    m2 = json.loads((cfg2.export_dir / "gitlab" / "gitlab-production" / e2 / "manifest.json").read_text())
    assert next(a for a in m2["artifacts"] if a["name"] == "gitlab-config.tar")["sensitive"] is True
    assert "etc/gitlab/gitlab-secrets.json" in tarfile.open(cfg2.export_dir / "gitlab" / "gitlab-production" / e2 / "gitlab-config.tar").getnames()


def test_gitlab_failure_publishes_nothing(cfgdir, gitlab_stub):
    cfg, tmp, _, raw = cfgdir
    docker("exec", gitlab_stub, "sh", "-c", "printf '#!/bin/sh\\nexit 3\\n' > /usr/local/bin/gitlab-backup")
    raw["gitlab"] = {"instances": [{"id": "gitlab-production", "deployment": "docker-compose", "project": "gitlab", "service": "gitlab"}]}
    cfg = config.parse(raw)
    with pytest.raises(ExportError) as e:
        runner.run_source(cfg, "gitlab-production", wait_for_slot=30)
    assert e.value.category == "gitlab_backup_failed"
    assert not (cfg.export_dir / "gitlab" / "gitlab-production").exists() or not list((cfg.export_dir / "gitlab" / "gitlab-production").glob("*"))


def test_yaml_roundtrip_is_loadable(cfgdir):
    cfg, tmp, _, raw = cfgdir
    p = tmp / "c.yaml"
    p.write_text(yaml.safe_dump(raw))
    assert config.load(p).server_id == "prod-1"


def test_gitlab_container_archive_is_removed_only_after_publication_and_stale_leftovers_are_cleaned(cfgdir, gitlab_stub, monkeypatch):
    from bexport import publish

    cfg, tmp, _, raw = cfgdir
    raw["gitlab"] = {"instances": [{"id": "gitlab-production", "deployment": "docker-compose", "project": "gitlab", "service": "gitlab"}]}
    cfg = config.parse(raw)
    ls = lambda: docker("exec", gitlab_stub, "ls", "/var/opt/gitlab/backups")  # noqa: E731
    # 1. publication fails: the in-container archive of THIS run is kept (it is the only copy once private staging is discarded)
    real = publish.publish
    monkeypatch.setattr(publish, "publish", lambda *a, **k: (_ for _ in ()).throw(ExportError("publish_permission", "simulated")))
    with pytest.raises(ExportError):
        runner.run_source(cfg, "gitlab-production", wait_for_slot=30)
    kept = [x for x in ls().split() if x.endswith("_gitlab_backup.tar") and x[:1] == "2"]
    assert len(kept) == 1, ls()
    assert not list(cfg.staging_dir.iterdir())  # private staging is cleaned
    monkeypatch.setattr(publish, "publish", real)
    # 2. the next run: a toolkit-named archive older than a day is removed, GitLab's own backups and fresh archives are never touched
    docker("exec", gitlab_stub, "sh", "-c", f"ago() {{ date -u -d @$(( $(date +%s) - $1 * 86400 )) '+%Y-%m-%d %H:%M:%S'; }}; touch -d \"$(ago 3)\" /var/opt/gitlab/backups/{kept[0]}; echo own > /var/opt/gitlab/backups/1700000000_2026_12_01_17.5.2_gitlab_backup.tar; touch -d \"$(ago 30)\" /var/opt/gitlab/backups/1700000000_2026_12_01_17.5.2_gitlab_backup.tar")
    eid = runner.run_source(cfg, "gitlab-production", wait_for_slot=30)
    left = ls()
    assert kept[0] not in left and "1700000000_2026_12_01_17.5.2_gitlab_backup.tar" in left  # stale toolkit archive gone; GitLab's own backup (even 30 days old) untouched
    assert eid not in left  # and after a SUCCESSFUL publication this run's own copy is removed too
    assert (cfg.export_dir / "gitlab" / "gitlab-production" / eid / "manifest.json").is_file()


def test_the_gitlab_configuration_archive_is_sensitive_when_it_holds_keys_or_secrets():
    from bexport.providers.gitlab import sensitive_config

    assert not sensitive_config(["/etc/gitlab/gitlab.rb"], False)
    assert sensitive_config(["/etc/gitlab/gitlab.rb"], True)
    assert sensitive_config(["/etc/gitlab/gitlab.rb", "/etc/gitlab/ssl"], False)  # TLS private keys
    assert sensitive_config(["/etc/gitlab/ssh_host_ed25519_key"], False)
    assert not sensitive_config(["/etc/gitlab/trusted-certs"], False)  # public CA certificates

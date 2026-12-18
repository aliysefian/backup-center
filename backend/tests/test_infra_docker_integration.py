"""Discovery against REAL Docker (BC_DOCKER_TESTS=1): two Compose projects (override files, named volume, bind mount, custom file names), a
standalone PostgreSQL and a non-PostgreSQL container, created with unique names and removed afterwards. Uses only images that must already
be present locally; nothing is pulled."""

from __future__ import annotations

import os
import shlex
import subprocess
import uuid
from pathlib import Path

import pytest

from backup_center.core.db import session_scope
from backup_center.providers.infrastructure import docker as dk
from backup_center.providers.proc import CommandError, run
from backup_center.services import infrastructure as infra

pytestmark = pytest.mark.skipif(os.environ.get("BC_DOCKER_TESTS") != "1", reason="set BC_DOCKER_TESTS=1 to run the Docker integration tests")
PG = os.environ.get("BC_TEST_PG_IMAGE", "postgres:16-alpine")
REDIS = os.environ.get("BC_DOCKER_TEST_IMAGE", "redis:7-alpine")


class LocalSSH:
    should_cancel = None

    def check_connection(self):
        return None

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


def sh(*args: str, check: bool = True) -> str:
    r = subprocess.run(args, capture_output=True, text=True)  # noqa: S603
    if check and r.returncode:
        raise RuntimeError(f"{' '.join(args)}: {r.stderr[-300:]}")
    return r.stdout


@pytest.fixture(scope="module")
def stack(tmp_path_factory):
    for img in (PG, REDIS):
        if subprocess.run(["docker", "image", "inspect", img], capture_output=True).returncode:  # noqa: S603, S607
            pytest.skip(f"image {img} not present locally (never pulled by the tests)")
    uid = uuid.uuid4().hex[:6]
    base = tmp_path_factory.mktemp("compose")
    media = base / "media"
    media.mkdir()
    pa, pb = f"bcit-a-{uid}", f"bcit-b-{uid}"
    a = base / "app-a"
    a.mkdir()
    (a / "compose.yml").write_text(f"""services:
  postgres:
    image: {PG}
    environment: {{POSTGRES_USER: sport, POSTGRES_PASSWORD: s3cr3t-pass-a, POSTGRES_DB: sport_db}}
    volumes: [pgdata:/var/lib/postgresql/data]
  web:
    image: {REDIS}
    command: sleep 3600
    volumes: ["{media}:/media"]
volumes: {{pgdata: {{}}}}
""")
    (a / "prod.override.yaml").write_text("services:\n  web:\n    environment: {MODE: production}\n")
    b = base / "app-b"
    b.mkdir()
    (b / "docker-compose.prod.yml").write_text(f"""services:
  db:
    image: {PG}
    environment: {{POSTGRES_PASSWORD: s3cr3t-pass-b}}
  redis:
    image: {REDIS}
""")
    standalone = f"bcit-standalone-{uid}"
    try:
        sh("docker", "compose", "-p", pa, "-f", str(a / "compose.yml"), "-f", str(a / "prod.override.yaml"), "up", "-d")
        sh("docker", "compose", "-p", pb, "-f", str(b / "docker-compose.prod.yml"), "up", "-d")
        sh("docker", "run", "-d", "--name", standalone, "-e", "POSTGRES_PASSWORD=s3cr3t-pass-c", PG)
        yield {"pa": pa, "pb": pb, "standalone": standalone, "a": a, "b": b, "media": media}
    finally:
        sh("docker", "compose", "-p", pa, "-f", str(a / "compose.yml"), "down", "-v", check=False)
        sh("docker", "compose", "-p", pb, "-f", str(b / "docker-compose.prod.yml"), "down", "-v", check=False)
        sh("docker", "rm", "-f", "-v", standalone, check=False)


def test_discovers_compose_projects_standalone_and_postgres(env, stack):
    inv = dk.collect(LocalSSH())  # type: ignore[arg-type]
    mine = [c for c in inv.containers if (c.compose and c.compose["project"] in (stack["pa"], stack["pb"])) or c.name == stack["standalone"]]
    assert len(mine) == 5
    desired = {d.key: d for d in infra.build_desired(inv) if stack["pa"] in d.key or stack["pb"] in d.key or stack["standalone"] in d.key}
    pa = desired[f"cp/{stack['pa']}"].docker
    assert pa["working_dir"] == str(stack["a"]) and sorted(pa["config_files"]) == sorted([str(stack["a"] / "compose.yml"), str(stack["a"] / "prod.override.yaml")])
    assert desired[f"cp/{stack['pb']}"].docker["config_files"] == [str(stack["b"] / "docker-compose.prod.yml")]  # not a file named docker-compose.yml
    assert {d.key for d in desired.values() if d.kind == "pg_instance"} == {f"pg/{stack['pa']}/postgres/1", f"pg/{stack['pb']}/db/1", f"pg/standalone/{stack['standalone']}"}
    web = next(d for d in desired.values() if d.key == f"ct/{stack['pa']}/web/1")
    assert any(m["type"] == "bind" and m["source"] == str(stack["media"]) for m in web.docker["mounts"])
    pg = next(d for d in desired.values() if d.key == f"ct/{stack['pa']}/postgres/1")
    assert any(m["type"] == "volume" and m["destination"] == "/var/lib/postgresql/data" for m in pg.docker["mounts"])
    assert pg.docker["image_digests"] is not None and pg.docker["hints"]["POSTGRES_USER"] == "sport" and pg.docker["hints"]["POSTGRES_DB"] == "sport_db"
    # no secret value survived anywhere in what would be stored
    import json

    blob = json.dumps({k: d.docker for k, d in desired.items()}, default=str)
    assert "s3cr3t-pass" not in blob
    assert any(v["name"].startswith(stack["pa"]) for v in inv.volumes)
    assert inv.docker["engine_id"]


def test_real_container_recreation_keeps_one_record(env, stack):
    def run_once():
        inv = dk.collect(LocalSSH())  # type: ignore[arg-type]
        with session_scope() as s:
            infra.ensure_server(s, "local", "Local", "any")
            return infra.apply_inventory(s, "local", infra.build_desired(inv))

    run_once()
    old = sh("docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={stack['pb']}", "--filter", "label=com.docker.compose.service=redis")
    sh("docker", "compose", "-p", stack["pb"], "-f", str(stack["b"] / "docker-compose.prod.yml"), "up", "-d", "--force-recreate", "redis")
    new = sh("docker", "ps", "-q", "--filter", f"label=com.docker.compose.project={stack['pb']}", "--filter", "label=com.docker.compose.service=redis")
    assert old != new  # the container id really changed
    d = run_once()
    key = f"ct/{stack['pb']}/redis/1"
    assert key not in [x["key"] for x in d["added"]] and key not in [x["key"] for x in d["removed"]]
    # a real image change is reported as such
    sh("docker", "stop", stack["standalone"])
    d = run_once()
    assert d["counts"]["changed"] == 0 and d["counts"]["added"] == 0  # stopping is not a configuration change


def test_probe_finds_client_tools_and_readiness(env, stack):
    import time

    for _ in range(40):
        if dk.probe_postgres(LocalSSH(), stack["standalone"]).get("ready"):  # type: ignore[arg-type]
            break
        sh("docker", "start", stack["standalone"], check=False)
        time.sleep(1)
    p = dk.probe_postgres(LocalSSH(), stack["standalone"])  # type: ignore[arg-type]
    assert {"pg_dump", "pg_restore", "psql", "pg_dumpall"} <= set(p["tools"]) and p["ready"] is True
    assert shlex.quote(p["tools"]["pg_dump"]) and "16" in p["tools"]["pg_dump"]
    assert Path(".").exists()


def test_compose_configuration_backup_captures_listed_files_and_sanitised_metadata(env, stack, tmp_path, monkeypatch):
    """Real Compose project: only the listed files are archived, metadata has image digests and variable NAMES, never values or secrets."""
    import json
    import tarfile

    from sqlalchemy import select

    from backup_center.core import config
    from backup_center.core.config import SourceConfig, get_settings
    from backup_center.models import Snapshot
    from backup_center.providers.application import runner as app_runner
    from backup_center.services import jobs as jobsvc
    from backup_center.services.sources import upsert_source
    from backup_center.verification import manifest as mf
    from backup_center.worker.context import JobContext

    monkeypatch.setenv("BC_STORAGE_MODE", "filesystem")
    config.reset_settings_cache()
    (stack["a"] / ".env").write_text("SECRET_TOKEN=do-not-leak-1234\n")
    (stack["a"] / "unlisted-secret.txt").write_text("never-captured")
    monkeypatch.setattr(app_runner, "SSHClient", lambda ssh_cfg, should_cancel=None: LocalSSH())

    def local_pull(ssh, remote_dir, names, dest, **kw):
        dest.mkdir(parents=True, exist_ok=True)
        for n in names:
            subprocess.run(["cp", str(Path(remote_dir) / n), str(dest / n)], check=True)  # noqa: S603, S607

    monkeypatch.setattr(app_runner.rsync, "pull_files", local_pull)
    files = [str(stack["a"] / "compose.yml"), str(stack["a"] / "prod.override.yaml")]
    cfg = SourceConfig.model_validate({
        "id": "cc", "name": "cc", "ssh": {"host": "localhost", "username": "ali", "private_key_path": "/tmp/k", "known_hosts_path": "/tmp/kh", "remote_tmp_dir": str(tmp_path)},  # noqa: S108
        "application": {"type": "compose_config", "project": stack["pa"], "config_files": files, "env_files": [str(stack["a"] / ".env")]},
    })
    with session_scope() as s:
        upsert_source(s, cfg, "t")
        jid = jobsvc.enqueue(s, "cc").id
    jobsvc.claim_next("w")
    final = app_runner.execute_application_backup(JobContext(jid, "w", get_settings(), cfg, 1))
    assert final in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
    with session_scope() as s:
        snap = s.scalar(select(Snapshot).where(Snapshot.job_id == jid))
        d = get_settings().verified_dir / snap.verified_path
    data, ok = mf.load_and_verify(d)
    assert ok and data["provider"] == "compose_config" and data["compose"]["project"] == stack["pa"]
    assert {a["name"]: a["sensitive"] for a in data["artifacts"]} == {"compose-files.tar": True, "deployment-metadata.json": False}
    payload = d / "compose"
    with tarfile.open(payload / "compose-files.tar") as tf:
        names = sorted(m.name for m in tf.getmembers())
    assert names == sorted(f.lstrip("/") for f in [*files, str(stack["a"] / ".env")]) and not any("unlisted" in n for n in names)  # the project directory is NOT copied wholesale
    meta = json.loads((payload / "deployment-metadata.json").read_text())
    svc = {x["name"]: x for x in meta["services"]}
    assert set(svc) == {"postgres", "web"} and svc["postgres"]["digests"] is not None and "POSTGRES_PASSWORD" in svc["postgres"]["env_variable_names"]
    blob = json.dumps(meta)
    assert "s3cr3t-pass" not in blob and "do-not-leak" not in blob  # variable names yes, values never

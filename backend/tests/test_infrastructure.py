"""Docker / Compose discovery: parsing, stable identities, lifecycle, API."""

from __future__ import annotations

import json
from typing import Any

import pytest
from conftest import login
from sqlalchemy import select

from backup_center.core.db import session_scope
from backup_center.models import InfraDiscoveryRun, InfraResource, InfraServer
from backup_center.providers.infrastructure import docker as dk
from backup_center.services import infrastructure as infra


def raw_container(name: str, *, cid: str = "a" * 64, image: str = "postgres:16", project: str | None = None, service: str | None = None, number: int = 1,
                  env: list[str] | None = None, mounts: list[dict[str, Any]] | None = None, state: str = "running", ports: dict[str, Any] | None = None,
                  config_files: str = "/srv/app/compose.yml,/srv/app/compose.override.yml", workdir: str = "/srv/app") -> dict[str, Any]:
    labels = {"org.opencontainers.image.title": "x", "secret.label": "do-not-keep"}
    if project:
        labels |= {"com.docker.compose.project": project, "com.docker.compose.service": service or name, "com.docker.compose.container-number": str(number),
                   "com.docker.compose.project.working_dir": workdir, "com.docker.compose.project.config_files": config_files, "com.docker.compose.oneoff": "False"}
    return {
        "Id": cid, "Name": "/" + name, "Image": "sha256:" + image.replace(":", "")[:8] * 8, "Created": "2026-01-01T00:00:00Z",
        "State": {"Status": state, "Running": state == "running", "StartedAt": "2026-01-02T00:00:00Z", "Health": {"Status": "healthy"}},
        "Config": {"Image": image, "Labels": labels, "Env": env or [], "ExposedPorts": ports or {}},
        "HostConfig": {"RestartPolicy": {"Name": "always"}}, "Mounts": mounts or [], "NetworkSettings": {"Networks": {f"{project or 'bridge'}_default": {}}, "Ports": ports or {}},
    }  # fmt: skip


PG_ENV = ["POSTGRES_USER=sport", "POSTGRES_PASSWORD=hunter2-super-secret", "POSTGRES_DB=sport_db", "POSTGRES_PASSWORD_FILE=/run/secrets/pg", "PGDATA=/var/lib/postgresql/data", "TZ=UTC", "API_TOKEN=tok-123456"]
PG_MOUNT = {"Type": "volume", "Name": "sport_pgdata", "Source": "/var/lib/docker/volumes/sport_pgdata/_data", "Destination": "/var/lib/postgresql/data", "RW": True}


def inventory(containers: list[dict[str, Any]], *, volumes: list[dict[str, Any]] | None = None, projects: list[dict[str, Any]] | None = None) -> dk.Inventory:
    return dk.Inventory(docker={"engine_id": "E1"}, containers=[dk.parse_container(c) for c in containers], volumes=volumes or [], compose_projects=projects or [], warnings=[])


def two_projects() -> list[dict[str, Any]]:
    return [
        raw_container("sport-postgres-1", cid="1" * 64, project="sport", service="postgres", env=PG_ENV, mounts=[PG_MOUNT], ports={"5432/tcp": {}}),
        raw_container("sport-web-1", cid="2" * 64, image="myapp:1.4", project="sport", service="web", env=["SECRET_KEY=abc"], mounts=[{"Type": "bind", "Source": "/srv/sport/media", "Destination": "/media", "RW": True}]),
        raw_container("tasks-db-1", cid="3" * 64, image="postgres:15", project="tasks", service="db", env=["POSTGRES_PASSWORD=x"], workdir="/srv/tasks", config_files="/srv/tasks/docker-compose.yaml"),
        raw_container("tasks-redis-1", cid="4" * 64, image="redis:7", project="tasks", service="redis", workdir="/srv/tasks", config_files="/srv/tasks/docker-compose.yaml"),
        raw_container("legacy-pg", cid="5" * 64, image="postgis/postgis:16-3.4", env=["POSTGRES_PASSWORD=x"]),
        raw_container("nginx-proxy", cid="6" * 64, image="nginx:1.27"),
    ]


# ---------------------------------------------------------------------------------------------- parsing
def test_environment_values_are_never_kept_except_the_allowlist():
    c = dk.parse_container(raw_container("pg", env=PG_ENV))
    blob = json.dumps(c.__dict__, default=str)
    assert "hunter2" not in blob and "tok-123456" not in blob and "do-not-keep" not in blob
    assert c.hints == {"POSTGRES_USER": "sport", "POSTGRES_DB": "sport_db", "POSTGRES_PASSWORD_FILE": "/run/secrets/pg"}  # a file *path* is a reference, not a secret
    assert "POSTGRES_PASSWORD" in c.env_names and "API_TOKEN" in c.env_names  # names only


def test_compose_metadata_with_multiple_and_custom_named_files():
    c = dk.parse_container(raw_container("x", project="p", service="s", config_files="/a/base.yaml,/a/prod.override.yaml,/a/.env.compose"))
    assert c.compose == {"project": "p", "service": "s", "working_dir": "/srv/app", "config_files": ["/a/base.yaml", "/a/prod.override.yaml", "/a/.env.compose"], "number": 1, "oneoff": False}


@pytest.mark.parametrize("image,signals", [("postgres:16", True), ("postgis/postgis:16-3.4", True), ("timescale/timescaledb:2.14-pg16", True), ("bitnami/postgresql:16", True), ("myorg/custom-db:1", False), ("redis:7", False), ("nginx", False)])
def test_postgres_signals_from_image(image, signals):
    assert bool(dk.parse_container(raw_container("c", image=image)).pg_signals) is signals


def test_postgres_is_not_guessed_from_the_name_alone():
    assert dk.parse_container(raw_container("postgres-backup-ui", image="nginx")).pg_signals == []
    assert "environment" in dk.parse_container(raw_container("custom", image="myorg/db:1", env=["POSTGRES_PASSWORD=x"])).pg_signals  # custom image, detected by its environment
    assert "data mount" in dk.parse_container(raw_container("custom", image="myorg/db:1", mounts=[PG_MOUNT])).pg_signals


# ---------------------------------------------------------------------------------------------- identities and lifecycle
def test_stable_identities_for_projects_services_standalone_and_instances():
    keys = {d.key: d.kind for d in infra.build_desired(inventory(two_projects()))}
    assert keys["cp/sport"] == "compose_project" and keys["cp/tasks"] == "compose_project"
    assert keys["svc/sport/postgres"] == "service" and keys["ct/sport/postgres/1"] == "container"
    assert keys["ct/standalone/legacy-pg"] == "container" and keys["ct/standalone/nginx-proxy"] == "container"
    # three separate PostgreSQL instances: two compose services and one standalone: never merged
    assert {k for k, v in keys.items() if v == "pg_instance"} == {"pg/sport/postgres/1", "pg/tasks/db/1", "pg/standalone/legacy-pg"}


def test_project_groups_services_working_dir_and_config_files():
    d = {x.key: x for x in infra.build_desired(inventory(two_projects()))}
    assert d["cp/sport"].docker["working_dir"] == "/srv/app" and d["cp/sport"].docker["config_files"] == ["/srv/app/compose.override.yml", "/srv/app/compose.yml"]
    assert d["cp/tasks"].docker["config_files"] == ["/srv/tasks/docker-compose.yaml"] and d["cp/tasks"].docker["services"] == ["db", "redis"]


def test_scaled_services_keep_separate_records():
    cs = [raw_container("w-1", cid="1" * 64, project="p", service="worker", number=1, image="app:1"), raw_container("w-2", cid="2" * 64, project="p", service="worker", number=2, image="app:1")]
    d = {x.key: x for x in infra.build_desired(inventory(cs))}
    assert "ct/p/worker/1" in d and "ct/p/worker/2" in d and d["svc/p/worker"].docker["replicas"] == 2


def apply(inv: dk.Inventory, server: str = "srv") -> dict[str, Any]:
    with session_scope() as s:
        infra.ensure_server(s, server, "Server", "any")
        return infra.apply_inventory(s, server, infra.build_desired(inv))


def test_discovery_is_idempotent_and_container_recreation_creates_no_duplicates(env):
    first = apply(inventory(two_projects()))
    assert first["counts"]["added"] > 0
    again = apply(inventory(two_projects()))
    assert again["counts"] == {"added": 0, "removed": 0, "reappeared": 0, "image_changed": 0, "mounts_changed": 0, "changed": 0}
    # `docker compose up --force-recreate`: new container ids and creation time, same image and mounts
    recreated = two_projects()
    for i, c in enumerate(recreated):
        c["Id"] = f"{i + 7}" * 64
        c["Created"] = "2026-06-01T00:00:00Z"
    again = apply(inventory(recreated))
    assert again["counts"]["added"] == 0 and again["counts"]["removed"] == 0 and again["counts"]["changed"] == 0
    with session_scope() as s:
        n = len(s.scalars(select(InfraResource).where(InfraResource.server_id == "srv")).all())
    assert n == first["counts"]["added"]


def test_changes_are_classified_and_missing_resources_are_kept_not_deleted(env):
    apply(inventory(two_projects()))
    changed = two_projects()
    changed[1]["Config"]["Image"] = "myapp:1.5"  # image changed
    changed[0]["Mounts"] = [{**PG_MOUNT, "Name": "other"}]  # mount changed
    del changed[3]  # tasks-redis-1 disappeared
    d = apply(inventory(changed))
    assert [x["key"] for x in d["image_changed"]] == ["ct/sport/web/1"] or "ct/sport/web/1" in [x["key"] for x in d["image_changed"]]
    assert "ct/sport/postgres/1" in [x["key"] for x in d["mounts_changed"]]
    assert "ct/tasks/redis/1" in [x["key"] for x in d["removed"]]
    with session_scope() as s:
        r = s.scalars(select(InfraResource).where(InfraResource.key == "ct/tasks/redis/1")).one()
        assert r.status == "missing" and r.missing_since is not None  # history kept
    back = apply(inventory(two_projects()))
    assert "ct/tasks/redis/1" in [x["key"] for x in back["reappeared"]]
    with session_scope() as s:
        assert s.scalars(select(InfraResource).where(InfraResource.key == "ct/tasks/redis/1")).one().status == "present"


def test_stopping_a_container_is_not_a_configuration_change(env):
    apply(inventory(two_projects()))
    stopped = two_projects()
    stopped[0]["State"] = {"Status": "exited", "Running": False}
    assert apply(inventory(stopped))["counts"]["changed"] == 0


def test_postgres_section_survives_rediscovery(env):
    apply(inventory(two_projects()))
    with session_scope() as s:
        r = s.scalars(select(InfraResource).where(InfraResource.key == "pg/sport/postgres/1")).one()
        infra.set_pg_section(r, status="confirmed", server_version="16.2", user="sport")
    apply(inventory(two_projects()))
    with session_scope() as s:
        r = s.scalars(select(InfraResource).where(InfraResource.key == "pg/sport/postgres/1")).one()
        assert infra.pg_section(r) == {"status": "confirmed", "server_version": "16.2", "user": "sport"}


def test_tree_groups_projects_standalone_and_instances(env):
    apply(inventory(two_projects(), volumes=[{"name": "sport_pgdata", "driver": "local", "compose_project": "sport", "compose_volume": "pgdata"}]))
    with session_scope() as s:
        t = infra.tree(s, "srv")
    assert {p["name"] for p in t["compose_projects"]} == {"sport", "tasks"}
    sport = next(p for p in t["compose_projects"] if p["name"] == "sport")
    assert {sv["name"] for sv in sport["services"]} == {"postgres", "web"} and [v["name"] for v in sport["volumes"]] == ["sport_pgdata"]
    assert {c["name"] for c in t["standalone"]} == {"legacy-pg", "nginx-proxy"}
    assert len(t["postgres_instances"]) == 3 and t["counts"]["pg_instance"] == 3


# ---------------------------------------------------------------------------------------------- API
def test_api_register_discover_and_exclude(env, client, source):
    viewer = login(client, "viewer")
    assert client.get("/api/v1/infrastructure/servers", headers=viewer).json()["items"] == []
    client.cookies.clear()
    admin = login(client, "admin")
    assert client.post("/api/v1/infrastructure/servers", json={"name": "Prod", "connection_source_id": "nope"}, headers=admin).status_code == 422
    r = client.post("/api/v1/infrastructure/servers", json={"name": "Production 01", "connection_source_id": source.id}, headers=admin)
    assert r.status_code == 201 and r.json()["id"] == source.id and r.json()["host"] == "prod.example.com"
    assert client.post("/api/v1/infrastructure/servers", json={"name": "again", "connection_source_id": source.id}, headers=admin).status_code == 409
    bad = client.patch(f"/api/v1/infrastructure/servers/{source.id}", json={"policy": {"defer_on_high_load": True}}, headers=admin)
    assert bad.status_code == 422  # load_threshold missing
    ok = client.patch(f"/api/v1/infrastructure/servers/{source.id}", json={"policy": {"max_concurrent_backups": 2, "max_per_instance": 1}, "discovery_scheduled": True, "discovery_interval_hours": 12}, headers=admin)
    assert ok.status_code == 200 and ok.json()["policy"]["max_concurrent_backups"] == 2 and ok.json()["discovery"]["interval_hours"] == 12
    client.cookies.clear()
    op = login(client, "op")
    j = client.post(f"/api/v1/infrastructure/servers/{source.id}/discover", headers=op)
    assert j.status_code == 202 and j.json()["kind"] == "infra_discovery"
    assert client.post("/api/v1/infrastructure/servers/missing/discover", headers=op).status_code == 404
    assert client.patch(f"/api/v1/infrastructure/servers/{source.id}", json={"name": "x"}, headers=op).status_code == 403
    apply(inventory(two_projects()), server=source.id)
    client.cookies.clear()
    viewer = login(client, "viewer")
    tree = client.get(f"/api/v1/infrastructure/servers/{source.id}/tree").json()
    assert tree["counts"]["compose_project"] == 2
    pg = tree["postgres_instances"][0]
    client.cookies.clear()
    admin = login(client, "admin")
    assert client.patch(f"/api/v1/infrastructure/resources/{pg['id']}", json={"excluded": True}, headers=admin).json()["excluded"] is True
    assert viewer is not None


def test_discovery_job_runs_next_to_an_active_backup(env, source):
    from backup_center.services import jobs as jobsvc

    with session_scope() as s:
        infra.ensure_server(s, "srv", "S", source.id)
        jobsvc.enqueue(s, source.id)
        j = jobsvc.enqueue(s, source.id, kind="infra_discovery", params={"server_id": "srv"})
        assert j.server_key == "prod.example.com:22"


def test_run_infra_discovery_job_records_history_and_diff(env, source, monkeypatch):
    """The worker job against a scripted host: records a run with its diff, updates the server, never touches backup sources."""
    from types import SimpleNamespace

    from backup_center.core.config import get_settings
    from backup_center.providers.ssh.client import SSHClient
    from backup_center.services import jobs as jobsvc
    from backup_center.worker import kinds
    from backup_center.worker.context import JobContext

    inv = inventory(two_projects())
    monkeypatch.setattr(dk, "collect", lambda ssh: inv)
    monkeypatch.setattr(dk, "probe_postgres", lambda ssh, name: {"tools": {"pg_dump": "pg_dump 16.2"}, "ready": True})
    monkeypatch.setattr(SSHClient, "exec", lambda self, *a, **k: SimpleNamespace(ok=True, stdout=""))
    with session_scope() as s:
        infra.ensure_server(s, "srv", "S", source.id)
        jid = jobsvc.enqueue(s, source.id, kind="infra_discovery", params={"server_id": "srv"}).id
    jobsvc.claim_next("w")
    assert kinds.run_infra_discovery(JobContext(jid, "w", get_settings(), source, 1)) == "COMPLETED"
    with session_scope() as s:
        run = s.scalars(select(InfraDiscoveryRun)).one()
        assert run.status == "completed" and run.summary["diff"]["counts"]["added"] > 0
        assert s.get(InfraServer, "srv").last_discovery_status == "completed"
        pg = s.scalars(select(InfraResource).where(InfraResource.key == "pg/sport/postgres/1")).one()
        assert pg.attrs["docker"]["tools"]["pg_dump"] == "pg_dump 16.2"


def test_scheduled_discovery_enqueues_when_due_and_not_twice(env, source):
    from datetime import timedelta

    from backup_center.models import Job
    from backup_center.models.base import utcnow

    with session_scope() as s:
        infra.ensure_server(s, "off", "Off", source.id)  # not scheduled: never enqueued
    with session_scope() as s:
        assert infra.enqueue_due_discoveries(s) == []
        s.get(InfraServer, "off").discovery = {"scheduled": True, "interval_hours": 6}
    with session_scope() as s:
        assert infra.enqueue_due_discoveries(s) == ["off"]
    with session_scope() as s:
        assert infra.enqueue_due_discoveries(s) == []  # a discovery is already active
        j = s.scalars(select(Job).where(Job.kind == "infra_discovery")).one()
        assert j.trigger == "scheduled"
        s.delete(j)
        s.add(InfraDiscoveryRun(server_id="off", started_at=utcnow() - timedelta(hours=1)))
    with session_scope() as s:
        assert infra.enqueue_due_discoveries(s) == []  # interval not elapsed
    with session_scope() as s:
        s.scalars(select(InfraDiscoveryRun)).one().started_at = utcnow() - timedelta(hours=7)
    with session_scope() as s:
        assert infra.enqueue_due_discoveries(s) == ["off"]


def test_compose_container_is_resolved_by_labels_when_the_compose_file_is_invalid_alone():
    """A project split over several files: `docker compose -f first.yml ps` fails ('service has neither an image nor a build context')."""
    from types import SimpleNamespace

    from backup_center.core.config import PostgresLogicalConfig
    from backup_center.providers.application.containers import ContainerRef

    calls: list[list[str]] = []

    class Ssh:
        def exec(self, argv, **kw):
            calls.append(argv)
            if argv[:2] == ["docker", "compose"]:
                raise AssertionError("the compose file must not be parsed")
            return SimpleNamespace(stdout=("c" * 64) + "\n", ok=True)

    app = PostgresLogicalConfig(deployment="docker-compose", compose_file="/srv/x/docker-compose.yml", compose_service="db", compose_project="x", username="u", databases=["a"])
    assert ContainerRef(app).resolve(Ssh()) == "c" * 64  # type: ignore[arg-type]
    assert "label=com.docker.compose.project=x" in calls[0] and "label=com.docker.compose.service=db" in calls[0]


def test_connection_test_does_not_fail_on_an_empty_database_scope_but_a_backup_still_does():
    from backup_center.worker.kinds import soften_empty_scope

    out = soften_empty_scope([{"name": "databases in scope", "ok": False, "detail": "none", "severity": "error"}, {"name": "ssh", "ok": False, "detail": "x", "severity": "error"}])
    assert out[0]["severity"] == "warning" and "approved" in out[0]["detail"]
    assert out[1]["severity"] == "error"  # real failures stay failures

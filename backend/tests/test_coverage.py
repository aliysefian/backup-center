"""Backup coverage is computed from the real source configuration: native, classic, application-provider, volume, directory and compose coverage."""

from __future__ import annotations

from typing import Any

import pytest
from conftest import login
from test_infrastructure import PG_ENV, PG_MOUNT, apply, inventory, raw_container

from backup_center.core.config import SourceConfig
from backup_center.core.db import session_scope
from backup_center.models import InfraResource
from backup_center.services import coverage as cov
from backup_center.services import infrastructure as infra
from backup_center.services.sources import upsert_source

SSH = {"host": "prod.example.com", "username": "backup-reader", "private_key_path": "/tmp/k", "known_hosts_path": "/tmp/kh"}  # noqa: S108


def src(id_: str, **sections: Any) -> SourceConfig:
    cfg = SourceConfig.model_validate({"id": id_, "name": id_, "ssh": SSH, **sections})
    with session_scope() as s:
        upsert_source(s, cfg, "t")
    return cfg


def logical(id_: str = "pg-sport", **over: Any) -> SourceConfig:
    return src(id_, application={"type": "postgresql_logical", "container": "sport-postgres-1", "username": "bk", "databases": ["sport_db"], **over})


def world(env_, extra_containers: list[dict[str, Any]] | None = None) -> None:
    cs = [
        raw_container("sport-postgres-1", cid="1" * 64, project="sport", service="postgres", env=PG_ENV, mounts=[PG_MOUNT], ports={"5432/tcp": {}}),
        raw_container("sport-web-1", cid="2" * 64, image="myapp:1.4", project="sport", service="web", mounts=[{"Type": "bind", "Source": "/srv/sport/media", "Destination": "/media", "RW": True}]),
        raw_container("sport-redis-1", cid="3" * 64, image="redis:7", project="sport", service="redis"),
        *(extra_containers or []),
    ]
    with session_scope() as s:
        infra.ensure_server(s, "srv", "Server", "conn")  # the connection source decides which sources belong to this server
    apply(inventory(cs, volumes=[{"name": "sport_pgdata", "driver": "local", "compose_project": "sport", "compose_volume": "pgdata"}]), server="srv")
    with session_scope() as s:
        # instance + databases as a discovery would record them
        infra.record_pg_discovery(s, "srv", "pg/sport/postgres/1", {"container": "sport-postgres-1", "server_version": "PostgreSQL 16.2", "port": 5432, "user": "bk"},
                                  [{"name": n, "size_bytes": 1, "owner": "o", "encoding": "UTF8", "collate": "C", "ctype": "C", "extensions": [], "can_connect": True, "backup_ready": True, "problems": []} for n in ("sport_db", "analytics", "postgres")])  # fmt: skip


@pytest.fixture()
def srv(env):
    conn = src("conn", directories=[{"name": "x", "remote_path": "/srv/unrelated/"}])
    world(env)
    return conn


def get(key: str) -> dict[str, Any]:
    with session_scope() as s:
        return cov.evaluate(s, "srv")["resources"][key]


def test_only_approved_databases_of_the_matching_instance_are_protected(srv):
    logical()
    assert get("pg/sport/postgres/1/db/sport_db")["status"] == "protected" and get("pg/sport/postgres/1/db/sport_db")["method"] == "postgresql_logical"
    assert get("pg/sport/postgres/1/db/analytics")["status"] == "not_protected"  # exists, not approved
    assert get("pg/sport/postgres/1")["status"] == "partially_protected"


def test_auto_include_and_excludes_change_the_result(srv):
    logical(auto_include_new=True, exclude_databases=["postgres"])
    assert get("pg/sport/postgres/1/db/analytics")["status"] == "protected"
    assert get("pg/sport/postgres/1/db/postgres")["status"] == "not_protected"  # excluded in the SOURCE: that source does not cover it


def test_resource_exclusion_flag_is_not_a_failure(srv):
    logical()
    with session_scope() as s:
        s.query(InfraResource).filter(InfraResource.key == "pg/sport/postgres/1/db/postgres").one().excluded = True
        s.query(InfraResource).filter(InfraResource.key == "pg/sport/postgres/1/db/analytics").one().excluded = True
    assert get("pg/sport/postgres/1/db/postgres")["status"] == "excluded"
    assert get("pg/sport/postgres/1")["status"] == "protected"  # the only non-excluded database is protected
    with session_scope() as s:
        summary = cov.evaluate(s, "srv")["summary"]
    assert summary["excluded_databases"] == 2 and summary["unprotected_databases"] == 0 and summary["coverage_percent"]["databases"] == 100.0


def test_other_source_on_another_instance_does_not_cover(srv):
    src("pg-other", application={"type": "postgresql_logical", "container": "some-other-postgres", "username": "bk", "databases": ["sport_db"]})
    assert get("pg/sport/postgres/1/db/sport_db")["status"] == "not_protected"


def test_classic_postgres_source_counts_by_container_and_database_list(srv):
    src("classic", postgresql={"mode": "docker", "docker_container": "sport-postgres-1", "username": "bk", "databases": [{"name": "sport_db"}, {"name": "analytics", "enabled": False}]})
    c = get("pg/sport/postgres/1/db/sport_db")
    assert c["status"] == "protected" and c["method"] == "postgresql_classic" and "classic" in c["notes"][0]
    assert get("pg/sport/postgres/1/db/analytics")["status"] == "not_protected"  # disabled in the classic source


def test_embedded_database_covered_by_gitlab_native_provider_is_not_reported_unprotected(env):
    src("conn", directories=[{"name": "x", "remote_path": "/srv/unrelated/"}])
    gitlab = raw_container("gitlab", cid="9" * 64, image="gitlab/gitlab-ce:17.5.2-ce.0", env=["POSTGRES_X=1"], mounts=[PG_MOUNT | {"Name": "gl", "Destination": "/var/opt/gitlab"}])
    with session_scope() as s:
        infra.ensure_server(s, "srv", "S", "conn")
    apply(inventory([gitlab]), server="srv")
    with session_scope() as s:
        infra.record_pg_discovery(s, "srv", "pg/standalone/gitlab", {"container": "gitlab"}, [{"name": "gitlabhq_production", "approved": False, "extensions": []}])
    src("gl", application={"type": "gitlab", "container": "gitlab"})
    d = get("pg/standalone/gitlab/db/gitlabhq_production")
    assert d["status"] == "protected" and d["method"] == "application:gitlab" and d["by"][0]["source_id"] == "gl"  # shows the covering provider and source
    assert get("ct/standalone/gitlab")["method"] == "application:gitlab"


def test_postgres_data_volume_copied_live_is_flagged_and_not_a_database_backup(srv):
    src("vols", docker={"containers": ["sport-postgres-1"], "include_volumes": True, "include_bind_mounts": False})
    v = get("vol/sport_pgdata")
    assert v["status"] == "partially_protected" and v["method"] == "docker_volume" and "not a consistent database backup" in v["notes"][0]
    assert get("pg/sport/postgres/1/db/sport_db")["status"] == "not_protected" and "live" in get("pg/sport/postgres/1/db/sport_db")["notes"][-1]
    logical()
    assert get("vol/sport_pgdata")["status"] == "partially_protected"  # one of three databases is covered: the volume is not fully protected through logical backups
    logical(auto_include_new=True)
    assert get("vol/sport_pgdata")["status"] == "protected" and get("vol/sport_pgdata")["method"] == "postgresql_logical"  # logical backup is the primary protection


def test_bind_mount_covered_by_directory_source_and_stateless_services(srv):
    src("media", directories=[{"name": "media", "remote_path": "/srv/sport/media/"}])
    assert get("ct/sport/web/1")["status"] == "protected" and get("ct/sport/web/1")["method"] == "file_backup"
    assert get("ct/sport/redis/1")["status"] == "not_applicable"  # no persistent mounts: nothing to protect


def test_compose_configuration_requires_every_file(srv):
    src("cc", application={"type": "compose_config", "project": "sport", "config_files": ["/srv/app/compose.yml"]})
    p = get("cp/sport")
    assert p["config"] == "partially_protected" and "compose.override.yml" in p["notes"][0]
    src("cc2", application={"type": "compose_config", "project": "sport", "config_files": ["/srv/app/compose.yml", "/srv/app/compose.override.yml"]})
    assert get("cp/sport")["config"] == "protected"


def test_project_status_is_not_fully_protected_while_a_required_part_is_missing(srv):
    logical(auto_include_new=True)
    src("cc", application={"type": "compose_config", "project": "sport", "config_files": ["/srv/app/compose.yml", "/srv/app/compose.override.yml"]})
    assert get("cp/sport")["status"] == "partially_protected"  # database protected, config protected, but web media is not
    src("media", directories=[{"name": "media", "remote_path": "/srv/sport/media/"}])
    assert get("cp/sport")["status"] == "protected"


def test_unknown_until_databases_were_discovered(env):
    src("conn", directories=[{"name": "x", "remote_path": "/srv/unrelated/"}])
    with session_scope() as s:
        infra.ensure_server(s, "srv", "S", "conn")
    apply(inventory([raw_container("db", project="p", service="db", env=PG_ENV, mounts=[PG_MOUNT])]), server="srv")
    assert get("pg/p/db/1")["status"] == "unknown" and "not been discovered" in get("pg/p/db/1")["notes"][0]


def test_duplicate_logical_sources_for_the_same_database_are_refused(srv, client):
    logical("first")
    admin = login(client, "admin")
    import subprocess

    key = "/tmp/_dupkey"  # noqa: S108
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", key, "-C", "t"], check=True, input=b"y\n")  # noqa: S603, S607
    body = {"config": {"id": "second", "name": "Second", "ssh": {"host": "prod.example.com", "username": "u"},
                       "application": {"type": "postgresql_logical", "container": "sport-postgres-1", "username": "bk", "databases": ["sport_db", "analytics"]}},
            "private_key": open(key).read(), "known_hosts": "prod.example.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl"}  # fmt: skip
    r = client.post("/api/v1/sources", json=body, headers=admin)
    assert r.status_code == 409 and "sport_db" in r.json()["error"]["message"]
    assert client.post("/api/v1/sources?allow_duplicate=true", json=body, headers=admin).status_code == 201


def test_coverage_and_summary_endpoints(srv, client):
    logical()
    admin = login(client, "admin")
    assert admin
    viewer = login(client, "viewer")
    r = client.get("/api/v1/infrastructure/servers/srv/coverage", headers=viewer)
    assert r.status_code == 200 and r.json()["resources"]["pg/sport/postgres/1/db/sport_db"]["status"] == "protected"
    t = client.get("/api/v1/infrastructure/summary", headers=viewer).json()
    assert t["totals"]["databases"] == 3 and t["totals"]["protected_databases"] == 1 and t["totals"]["unprotected_databases"] == 2 and t["totals"]["database_coverage_percent"] == 33.3
    assert client.get("/api/v1/infrastructure/servers/nope/coverage", headers=viewer).status_code == 404


def test_postgres_instance_details_endpoint(srv, client):
    logical(auto_include_new=True)
    viewer = login(client, "viewer")
    with session_scope() as s:
        iid = s.query(InfraResource).filter(InfraResource.key == "pg/sport/postgres/1").one().id
    r = client.get(f"/api/v1/infrastructure/resources/{iid}/postgres", headers=viewer)
    assert r.status_code == 200
    d = r.json()
    assert d["container"] == "sport-postgres-1" and d["pg"]["status"] == "confirmed" and d["totals"]["databases"] == 3 and d["totals"]["protected"] == 3
    assert {x["name"] for x in d["databases"]} == {"sport_db", "analytics", "postgres"} and d["sources"] == ["pg-sport"] and d["last_successful_backup"] is None
    assert client.get("/api/v1/infrastructure/resources/nope/postgres", headers=viewer).status_code == 404


def test_generic_restore_test_of_a_postgresql_snapshot_runs_the_application_restore_test(srv, client):
    from backup_center.models import Job, Snapshot
    from backup_center.models.base import utcnow

    logical(auto_include_new=True)
    with session_scope() as s:
        s.add(Snapshot(source_id="pg-sport", job_id="jx", created_at=utcnow(), storage_mode="filesystem", verified_path="x/jx", logical_size=1, application={"type": "postgresql_logical"}))
        sid = s.query(Snapshot).filter(Snapshot.job_id == "jx").one().id
    op = login(client, "op")
    assert client.post(f"/api/v1/snapshots/{sid}/verify", json={"restore_test": True}, headers=op).status_code == 403
    r = client.post(f"/api/v1/snapshots/{sid}/verify", json={"restore_test": True}, headers=login(client, "admin"))
    assert r.status_code == 202, r.text
    with session_scope() as s:
        assert s.get(Job, r.json()["id"]).kind == "app_restore_test"

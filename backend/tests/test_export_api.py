"""Read-only Backup Export API: registration (per-server key), host key approval, proposed configuration, source creation, import, retry, migration state."""

from __future__ import annotations

import stat
import sys
from pathlib import Path

import pytest
import yaml
from conftest import login
from sqlalchemy import select

from backup_center.core.config import SourceConfig, get_settings
from backup_center.core.db import session_scope
from backup_center.models import ExportCatalog, ExportStatus, InfraServer, Job, Source
from backup_center.services import export as exportsvc
from backup_center.services.sources import upsert_source

TOOLKIT = Path(__file__).resolve().parents[2] / "tools" / "backup-export"
sys.path.insert(0, str(TOOLKIT))
from bexport import config as bxconfig  # noqa: E402

API = "/api/v1/export"


@pytest.fixture()
def srv(client, monkeypatch):
    """A registered read-only export server, as an administrator."""
    fp = "SHA256:" + "A" * 43
    monkeypatch.setattr("backup_center.api.routes.export.scan_host_key", lambda host, port, timeout=15: [{"known_hosts_line": f"{host} ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEXAMPLEEXAMPLEEXAMPLEEXAMPLEEXAMPLEEXAMPLEEXAM", "fingerprint": fp, "type": "ED25519", "bits": "256"}])
    adm = login(client, "admin")
    r = client.post(f"{API}/servers", json={"id": "prod1", "name": "Production 1", "host": "prod1.example.com", "production_server_id": "prod-1"}, headers=adm)
    assert r.status_code == 201, r.text
    return {"adm": adm, "reg": r.json(), "fp": fp}


def test_registration_generates_a_per_server_key_and_never_returns_the_private_key(client, srv):
    reg = srv["reg"]
    assert reg["public_key"].startswith("ssh-ed25519 ") and reg["key_fingerprint"].startswith("SHA256:") and reg["authorized_keys_line"].startswith("restrict ssh-ed25519 ")
    assert "PRIVATE" not in str(reg) and len(reg["steps"]) >= 6
    with session_scope() as s:
        src = s.get(Source, "prod1-export")
        cfg = SourceConfig.from_stored(src.config)
        assert cfg.ssh.mode == "read_only_export" and cfg.ssh.username == "backup-export" and cfg.application.type == "export_import" and cfg.application.server_id == "prod-1"
        assert s.get(InfraServer, "prod1").connection_source_id == "prod1-export"
        key = Path(cfg.ssh.private_key_path)
        assert key.is_file() and stat.S_IMODE(key.stat().st_mode) == 0o600
        assert not Path(cfg.ssh.known_hosts_path).exists()  # no host key is trusted until an administrator approves it
    other = client.post(f"{API}/servers", json={"id": "prod2", "name": "P2", "host": "prod2.example.com"}, headers=srv["adm"]).json()
    assert other["public_key"] != reg["public_key"]  # one key pair per server


def test_roles_and_duplicate_registration(client, srv):
    assert client.post(f"{API}/servers", json={"id": "x", "name": "x", "host": "h.example.com"}, headers=login(client, "op")).status_code == 403
    assert client.post(f"{API}/servers", json={"id": "x", "name": "x", "host": "h.example.com"}, headers=login(client, "viewer")).status_code == 403
    v = login(client, "viewer")
    assert client.get(f"{API}/servers", headers=v).status_code == 200
    assert client.get(f"{API}/servers/prod1/setup", headers=v).status_code == 403  # key material and install steps are admin-only
    assert client.post(f"{API}/servers/prod1/hostkey/approve", json={"fingerprint": srv["fp"]}, headers=login(client, "op")).status_code == 403
    assert client.post(f"{API}/servers", json={"id": "prod1", "name": "again", "host": "h.example.com"}, headers=login(client, "admin")).status_code == 409


def test_host_key_is_trusted_only_for_the_fingerprint_the_administrator_read_on_the_server(client, srv):
    h = srv["adm"]
    bad = client.post(f"{API}/servers/prod1/hostkey/approve", json={"fingerprint": "SHA256:" + "B" * 43}, headers=h)
    assert bad.status_code == 409 and "nothing was trusted" in bad.json()["error"]["message"]
    assert client.post(f"{API}/servers/prod1/hostkey/approve", json={"fingerprint": "not-a-fingerprint"}, headers=h).status_code == 422
    with session_scope() as s:
        assert not Path(SourceConfig.from_stored(s.get(Source, "prod1-export").config).ssh.known_hosts_path).exists()
    ok = client.post(f"{API}/servers/prod1/hostkey/approve", json={"fingerprint": srv["fp"]}, headers=h)
    assert ok.status_code == 200
    with session_scope() as s:
        kh = Path(SourceConfig.from_stored(s.get(Source, "prod1-export").config).ssh.known_hosts_path)
        assert "ssh-ed25519" in kh.read_text() and stat.S_IMODE(kh.stat().st_mode) == 0o600
    # a second approval is a replacement of a pinned identity: refused unless explicit
    assert client.post(f"{API}/servers/prod1/hostkey/approve", json={"fingerprint": srv["fp"]}, headers=h).status_code == 409
    assert client.post(f"{API}/servers/prod1/hostkey/approve", json={"fingerprint": srv["fp"], "replace": True}, headers=h).status_code == 200
    scan = client.post(f"{API}/servers/prod1/hostkey/scan", headers=h).json()
    assert scan["keys"][0]["fingerprint"] == srv["fp"] and scan["approved"] is True


def test_proposed_configuration_is_valid_for_the_real_toolkit_and_refuses_unsafe_input(client, srv):
    h = srv["adm"]
    body = {"postgresql": [{"id": "sport-db", "project": "sport", "service": "postgres", "username": "backup_user", "databases": ["sport"], "credential_ref": "sport-backup"},
                           {"id": "standalone-db", "deployment": "docker", "container": "pg1", "databases": ["a", "b"]}],
            "gitlab": [{"id": "gitlab", "project": "gitlab", "service": "gitlab"}], "files": [{"id": "media", "path": "/opt/sport/media"}]}  # fmt: skip
    r = client.post(f"{API}/servers/prod1/config-template", json=body, headers=h)
    assert r.status_code == 200
    text = r.json()["yaml"]
    cfg = bxconfig.parse(yaml.safe_load(text))  # the real production-side parser accepts it
    assert cfg.server_id == "prod-1" and [p.id for p in cfg.postgresql] == ["sport-db", "standalone-db"] and cfg.postgresql[0].databases == ["sport"]
    assert "password:" not in text.lower()  # credentials are only referenced by file name
    assert cfg.gitlab[0].enabled is True and all(f.enabled for f in cfg.files) and all(p.enabled for p in cfg.postgresql)  # what the wizard generates for immediate deployment says so explicitly; nothing is silently disabled
    assert 'enabled: true' in text and text.count('enabled: true') == 4
    for bad in ({"files": [{"id": "x", "path": "/etc/shadow"}]}, {"files": [{"id": "x", "path": "/opt/../etc"}]}, {"files": [{"id": "x", "path": "/var"}]}, {"files": [{"id": "x", "path": "/run/docker.sock"}]},
                {"postgresql": [{"id": "p", "project": "a", "service": "b", "databases": []}]}, {"postgresql": [{"id": "BAD ID", "project": "a", "service": "b", "databases": ["x"]}]},
                {"postgresql": [{"id": "p", "project": "a b", "service": "b", "databases": ["x"]}]}, {"postgresql": [{"id": "p", "project": "a", "service": "b", "databases": ["x\ny"]}]},
                {"files": [{"id": "dup", "path": "/opt/a/b"}, {"id": "dup", "path": "/opt/a/c"}]}):  # fmt: skip
        assert client.post(f"{API}/servers/prod1/config-template", json=bad, headers=h).status_code == 422, bad


def publish_status(inv):
    with session_scope() as s:
        row = exportsvc.status_row(s, "prod1-export")
        row.inventory = {"schema_version": 1, "sources": inv}
        row.schedules = {"schema_version": 1, "sources": [{"id": x["id"], "expected_interval_hours": 6} for x in inv]}
        row.status_fetched_at = exportsvc.utcnow()


def test_import_sources_are_created_only_for_what_the_server_reports(client, srv):
    h = srv["adm"]
    publish_status([{"id": "sport-db", "provider": "postgresql_logical", "enabled": True}, {"id": "media", "provider": "files", "enabled": True}])
    assert client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": ["nope"]}, headers=h).status_code == 422
    r = client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": ["sport-db", "media"]}, headers=h)
    assert r.status_code == 201 and r.json()["created"] == ["prod1-sport-db", "prod1-media"]
    again = client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": ["media"]}, headers=h).json()
    assert again["created"] == [] and again["already_existed"] == ["prod1-media"]
    with session_scope() as s:
        c = SourceConfig.from_stored(s.get(Source, "prod1-sport-db").config)
        assert c.ssh.mode == "read_only_export" and c.application.export_provider == "postgresql_logical" and c.application.expected_interval_hours == 6
        assert c.schedule.enabled is False and c.objectives.rpo_hours == 10
        assert Path(c.ssh.private_key_path).parent.name == "prod1-sport-db" and stat.S_IMODE(Path(c.ssh.private_key_path).stat().st_mode) == 0o600  # its own copy of the key
    d = client.get(f"{API}/servers/prod1", headers=h).json()
    assert {x["export_source_id"] for x in d["sources"]} == {"sport-db", "media"} and d["unimported_sources"] == []
    cov = {x["export_source_id"]: x["status"] for x in d["coverage"]["sources"]}
    assert cov == {"sport-db": "unknown", "media": "unknown"}  # nothing imported and no successful look yet: unknown, not "failed" and d["coverage"]["infrastructure"] == "unknown"


def test_import_and_discover_enqueue_read_only_jobs_and_nothing_can_trigger_a_remote_backup(client, srv):
    h = srv["adm"]
    publish_status([{"id": "media", "provider": "files"}])
    client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": ["media"]}, headers=h)
    d = client.post(f"{API}/sources/prod1-media/discover", headers=h)
    assert d.status_code == 202 and d.json()["kind"] == "export_discovery"
    i = client.post(f"{API}/sources/prod1-media/import", headers=h)
    assert i.status_code == 202 and i.json()["kind"] == "backup"
    assert client.post(f"{API}/sources/prod1-media/import", headers=h).status_code == 409  # one import at a time
    assert client.post(f"{API}/sources/prod1-export/import", headers=h).status_code == 409  # the connection source has no exports of its own
    assert client.post(f"{API}/servers/prod1/test", headers=h).status_code == 202
    routes = {(m, r.path) for r in client.app.routes if hasattr(r, "methods") for m in r.methods if r.path.startswith("/api/v1/export")}
    assert not any("backup" in p and "import" not in p and "sources" not in p for _, p in routes)  # no 'run production backup' endpoint exists
    assert client.post("/api/v1/infrastructure/servers/prod1/discover", headers=h).status_code == 409  # Docker discovery needs commands: refused for this server


def test_retry_rules(client, srv):
    h = srv["adm"]
    publish_status([{"id": "media", "provider": "files"}])
    client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": ["media"]}, headers=h)
    with session_scope() as s:
        from datetime import UTC, datetime

        rows = {st: ExportCatalog(source_id="prod1-media", export_source_id="media", export_id=f"2026010{i}T000000Z-0000000{i}", server_id="prod-1", provider="files", manifest_sha256="a" * 64, state=st, completed_at=datetime.now(UTC))
                for i, st in enumerate(("failed", "rejected", "expired", "imported"), 1)}
        s.add_all(rows.values())
        s.flush()
        ids = {k: v.id for k, v in rows.items()}
    assert client.post(f"{API}/catalog/{ids['rejected']}/retry", headers=h).status_code == 409  # a rejected manifest is never trusted again
    assert client.post(f"{API}/catalog/{ids['expired']}/retry", headers=h).status_code == 409  # it no longer exists remotely
    assert client.post(f"{API}/catalog/{ids['imported']}/retry", headers=h).status_code == 409
    assert client.post(f"{API}/catalog/nope/retry", headers=h).status_code == 404
    ok = client.post(f"{API}/catalog/{ids['failed']}/retry", headers=h)
    assert ok.status_code == 202
    with session_scope() as s:
        assert s.get(ExportCatalog, ids["failed"]).state == "discovered"


def test_migration_is_not_security_complete_until_the_old_access_is_revoked(client, srv):
    h = srv["adm"]
    # a legacy source on the same host with an unrestricted SSH connection
    legacy = SourceConfig.model_validate({"id": "legacy-db", "name": "legacy", "ssh": {"host": "prod1.example.com", "username": "root", "private_key_path": "/k", "known_hosts_path": "/kh"},
                                          "directories": [{"name": "d", "remote_path": "/srv/d"}], "schedule": {"enabled": True, "times": ["02:00"]}})  # fmt: skip
    with session_scope() as s:
        upsert_source(s, legacy, "t")
    m = client.get(f"{API}/servers/prod1/migration", headers=login(client, "viewer")).json()
    h = login(client, "admin")
    assert m["legacy_sources"][0]["source_id"] == "legacy-db" and m["security_complete"] is False
    done = {x["key"]: x["done"] for x in m["steps"]}
    assert done["legacy_schedules_disabled"] is False and done["legacy_credentials_revoked"] is False and done["toolkit_installed"] is False
    # acknowledgements alone never complete it: the computed steps still gate it
    r = client.put(f"{API}/servers/prod1/migration", json={"recovery_validated": True, "admin_approved": True, "legacy_credentials_revoked": True}, headers=h).json()
    assert r["security_complete"] is False
    with session_scope() as s:
        s.get(Source, "legacy-db").enabled = False
        row = exportsvc.status_row(s, "prod1-export")
        row.status_fetched_at = exportsvc.utcnow()
    publish_status([{"id": "media", "provider": "files"}])
    client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": ["media"]}, headers=h)
    from datetime import UTC, datetime

    from backup_center.models import Snapshot

    with session_scope() as s:
        s.add(Snapshot(source_id="prod1-media", job_id="j1", created_at=datetime.now(UTC), storage_mode="filesystem", verified_path="x", logical_size=1, verification_class="STRUCTURE_VERIFIED"))
    final = client.get(f"{API}/servers/prod1/migration", headers=h).json()
    assert final["security_complete"] is True, final["steps"]
    # the administrator statement about revoked credentials is what gates it, and it is labelled as such
    revoked = next(x for x in final["steps"] if x["key"] == "legacy_credentials_revoked")
    assert "administrator statement" in revoked["verified_by"]
    client.put(f"{API}/servers/prod1/migration", json={"legacy_credentials_revoked": False}, headers=h)
    assert client.get(f"{API}/servers/prod1/migration", headers=h).json()["security_complete"] is False


def test_scheduler_discovery_runs_at_the_interval_and_records_failed_looks(client, srv):
    h = srv["adm"]
    publish_status([{"id": "media", "provider": "files"}])
    client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": ["media"]}, headers=h)
    from datetime import timedelta

    with session_scope() as s:
        assert exportsvc.enqueue_due_discoveries(s) == ["prod1-media"]  # never looked yet
    with session_scope() as s:
        for j in s.scalars(select(Job)).all():
            j.state = "COMPLETED"
        exportsvc.record_connection(s, "prod1-media", RuntimeError("down"))  # a FAILED look counts too: no hammering an unreachable server
    with session_scope() as s:
        assert exportsvc.enqueue_due_discoveries(s) == []
        s.get(ExportStatus, "prod1-media").last_connect_at = exportsvc.utcnow() - timedelta(minutes=45)
    with session_scope() as s:
        assert exportsvc.enqueue_due_discoveries(s) == ["prod1-media"]


def test_data_dir_secrets_are_not_exposed_by_the_source_api(client, srv):
    h = srv["adm"]
    r = client.get("/api/v1/sources/prod1-export", headers=h)
    assert r.status_code == 200 and "PRIVATE KEY" not in r.text and "BEGIN OPENSSH" not in r.text
    assert get_settings() is not None


def test_a_backup_group_with_an_export_source_imports_and_never_generates_on_the_server(client, srv):
    h = srv["adm"]
    publish_status([{"id": "media", "provider": "files"}, {"id": "sport-db", "provider": "postgresql_logical"}])
    client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": ["media", "sport-db"]}, headers=h)
    body = {"id": "sport", "name": "Sport", "components": [{"source_id": "prod1-sport-db", "role": "database"}, {"source_id": "prod1-media", "role": "files"}]}
    r = client.post("/api/v1/groups", json=body, headers=h)
    assert r.status_code == 201, r.text
    run = client.post("/api/v1/groups/sport/run", headers=h)
    assert run.status_code == 202
    from backup_center.services import groups as groupsvc

    groupsvc.advance_all()
    with session_scope() as s:
        jobs = s.scalars(select(Job).where(Job.source_id.in_(("prod1-sport-db", "prod1-media")))).all()
        assert jobs and {j.kind for j in jobs} == {"backup"}  # the component's job is an IMPORT of what the server published (a 'backup' job of an export_import source)
        for j in jobs:
            cfg = SourceConfig.from_stored(s.get(Source, j.source_id).config)
            assert cfg.ssh.mode == "read_only_export"  # and such a job has no command channel (guard tested elsewhere)


def test_hostile_inventory_ids_never_reach_the_filesystem(client, srv):
    h = srv["adm"]
    evil = "../../../../tmp/bc-evil"
    publish_status([{"id": evil, "provider": "files"}, {"id": "ok", "provider": "rm -rf"}])
    r = client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": [evil]}, headers=h)
    assert r.status_code == 422
    assert client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": ["ok"]}, headers=h).status_code == 422  # unknown provider
    assert not Path("/tmp/bc-evil").exists() and not list((get_settings().data_dir / "secrets").glob("*evil*")) and not list((get_settings().data_dir / "secrets").glob("prod1-ok*"))
    bad = client.post(f"{API}/servers", json={"id": "p9", "name": "x", "host": "h.example.com", "username": "bad user; rm"}, headers=h)
    assert bad.status_code == 422 and not (get_settings().data_dir / "secrets" / "p9-export").exists()  # nothing is written for a rejected registration


def test_unsafe_local_paths_are_refused_before_a_batch_command_is_built(tmp_path):
    from backup_center.providers.export import sftp as m

    for bad in ('/tmp/a"b', "/tmp/a\nb", "-evil"):
        with pytest.raises(ValueError):
            m.check_local(Path(bad))
    assert m.check_local(tmp_path / "ok")


def test_registering_over_an_existing_id_explains_the_clash_and_offers_a_free_one(client, srv):
    h = srv["adm"]
    r = client.post(f"{API}/servers", json={"id": "prod1", "name": "again", "host": "h.example.com"}, headers=h)
    assert r.status_code == 409
    m = r.json()["error"]["message"]
    assert "'prod1'" in m and "prod1-ro" in m and "retire/delete" in m
    # the same id used by the OLD way (an Infrastructure server) clashes too
    from backup_center.services import infrastructure as infra

    with session_scope() as s:
        s.add(Source(id="old-src", name="old", enabled=True, config=SourceConfig.model_validate({"id": "old-src", "name": "old", "ssh": {"host": "h2.example.com", "username": "u", "private_key_path": "/k", "known_hosts_path": "/kh"}, "directories": [{"name": "d", "remote_path": "/srv/d"}]}).model_dump(mode="json"), revision=1))
        infra.ensure_server(s, "legacy", "Legacy", "old-src")
    r2 = client.post(f"{API}/servers", json={"id": "legacy", "name": "x", "host": "h2.example.com"}, headers=h)
    assert r2.status_code == 409 and "Infrastructure server" in r2.json()["error"]["message"]
    assert client.post(f"{API}/servers", json={"id": "legacy-ro", "name": "x", "host": "h2.example.com"}, headers=h).status_code == 201


def _legacy(host="prod1.example.com", sid="legacy-db"):
    cfg = SourceConfig.model_validate({"id": sid, "name": sid, "ssh": {"host": host, "username": "root", "private_key_path": "/k", "known_hosts_path": "/kh"}, "directories": [{"name": "d", "remote_path": "/srv/d"}], "schedule": {"enabled": True, "times": ["02:00"]}})
    with session_scope() as s:
        upsert_source(s, cfg, "t")


def test_the_old_way_can_be_disabled_and_re_enabled_without_losing_anything(client, srv):
    h = srv["adm"]
    _legacy()
    _legacy("other.example.com", "elsewhere")
    r = client.post(f"{API}/servers/prod1/legacy/legacy-db/disable", json={}, headers=h)
    assert r.status_code == 200 and r.json()["enabled"] is False and "revoke" in r.json()["note"]
    with session_scope() as s:
        assert s.get(Source, "legacy-db").enabled is False
    m = client.get(f"{API}/servers/prod1/migration", headers=h).json()
    assert {x["key"]: x["done"] for x in m["steps"]}["legacy_schedules_disabled"] is True
    assert client.post(f"{API}/servers/prod1/legacy/elsewhere/disable", json={}, headers=h).status_code == 409  # another host: not this server's legacy source
    assert client.post(f"{API}/servers/prod1/legacy/nope/disable", json={}, headers=h).status_code == 404
    assert client.post(f"{API}/servers/prod1/legacy/legacy-db/disable", json={"disabled": False}, headers=h).json()["enabled"] is True
    with session_scope() as s:  # a running job of the old source blocks disabling it
        s.add(Job(id="runjob", source_id="legacy-db", kind="backup", trigger="manual", state="FILE_TRANSFER"))
    busy = client.post(f"{API}/servers/prod1/legacy/legacy-db/disable", json={}, headers=h)
    assert busy.status_code == 409 and "running" in busy.json()["error"]["message"]
    assert client.post(f"{API}/servers/prod1/legacy/legacy-db/disable", json={}, headers=login(client, "op")).status_code == 403


def test_delete_removes_an_unused_registration_including_its_stored_key(client, srv):
    h = srv["adm"]
    publish_status([{"id": "media", "provider": "files"}])
    client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": ["media"]}, headers=h)
    client.post(f"{API}/servers/prod1/test", headers=h)  # leaves a (finished) job behind: it must not block deletion
    with session_scope() as s:
        for j in s.scalars(select(Job)).all():
            j.state = "COMPLETED"
        key_dir = Path(SourceConfig.from_stored(s.get(Source, "prod1-export").config).ssh.private_key_path).parent
    assert key_dir.exists()
    r = client.delete(f"{API}/servers/prod1", headers=h)
    assert r.status_code == 200 and set(r.json()["sources"]) == {"prod1-export", "prod1-media"} and "authorized_keys" in r.json()["note"]
    with session_scope() as s:
        assert s.get(Source, "prod1-export") is None and s.get(Source, "prod1-media") is None and s.get(InfraServer, "prod1") is None
        assert not s.scalars(select(Job)).all() and not s.scalars(select(ExportStatus)).all()
    assert not key_dir.exists()
    assert client.post(f"{API}/servers", json={"id": "prod1", "name": "again", "host": "prod1.example.com"}, headers=h).status_code == 201  # the id is free again


def test_delete_is_refused_while_a_job_runs_or_backups_exist_and_retire_keeps_everything(client, srv):
    from datetime import UTC, datetime

    from backup_center.models import BackupGroup, BackupGroupComponent, Snapshot

    h = srv["adm"]
    publish_status([{"id": "media", "provider": "files"}])
    client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": ["media"]}, headers=h)
    r = client.post(f"{API}/sources/prod1-media/import", headers=h)  # a queued import = an active job
    assert r.status_code == 202
    busy = client.delete(f"{API}/servers/prod1", headers=h)
    assert busy.status_code == 409 and "job is running" in busy.json()["error"]["message"]
    assert client.post(f"{API}/servers/prod1/retire", headers=h).status_code == 409
    with session_scope() as s:
        for j in s.scalars(select(Job)).all():
            j.state = "COMPLETED"
        s.add(Snapshot(source_id="prod1-media", job_id="j1", created_at=datetime.now(UTC), storage_mode="filesystem", verified_path="x", logical_size=1))
    kept = client.delete(f"{API}/servers/prod1", headers=h)
    assert kept.status_code == 409 and "Retire" in kept.json()["error"]["message"] and "kept" in kept.json()["error"]["message"]
    ret = client.post(f"{API}/servers/prod1/retire", headers=h)
    assert ret.status_code == 200 and set(ret.json()["disabled_sources"]) == {"prod1-export", "prod1-media"}
    with session_scope() as s:
        assert s.get(Source, "prod1-media").enabled is False and s.get(Source, "prod1-export").enabled is False
        assert s.scalars(select(Snapshot).where(Snapshot.source_id == "prod1-media")).all()  # the recovery point is still there
        s.add(BackupGroup(id="g", name="g"))
        s.flush()
    assert client.delete(f"{API}/servers/prod1", headers=login(client, "op")).status_code == 403
    assert BackupGroupComponent is not None


def test_deleting_a_plain_source_lets_the_same_id_be_created_again(client):
    """The configuration history of a deleted source used to stay behind and collide with the new source of the same id."""
    h = login(client, "admin")
    _legacy(sid="reuse-me")
    assert client.delete("/api/v1/sources/reuse-me", headers=h).status_code == 204
    _legacy(sid="reuse-me")  # would raise IntegrityError before
    with session_scope() as s:
        assert s.get(Source, "reuse-me") is not None


def test_an_import_source_can_be_assigned_to_an_s3_repository_and_its_snapshots_are_queued_for_copy(client, srv):
    from datetime import UTC, datetime

    from backup_center.models import ReplicationJob, Snapshot, StorageRepository
    from backup_center.services import offsite

    h = srv["adm"]
    publish_status([{"id": "media", "provider": "files"}])
    client.post(f"{API}/servers/prod1/sources", json={"export_source_ids": ["media"]}, headers=h)
    with session_scope() as s:
        s.add(StorageRepository(id="r1", name="s3-main", provider="s3", bucket="b", enabled=False, assignments={}))
        s.add(Snapshot(id="snap1", source_id="prod1-media", job_id="j1", created_at=datetime.now(UTC), storage_mode="filesystem", verified_path="x", logical_size=10))
    r = client.patch("/api/v1/offsite/repositories/r1", json={"assignments": {"prod1-media": ["*"]}}, headers=h)
    assert r.status_code == 200, r.text
    assert client.patch("/api/v1/offsite/repositories/r1", json={"assignments": {"prod1-export": ["*"], "ghost": ["*"]}}, headers=h).status_code == 422  # unknown source
    client.patch("/api/v1/offsite/repositories/r1", json={"assignments": {"prod1-media": ["*"]}}, headers=h)
    with session_scope() as s:
        s.get(StorageRepository, "r1").enabled = True
        assert offsite.enqueue_snapshot(s, s.get(Snapshot, "snap1"))  # what the worker does after every committed backup, imported ones included
        assert offsite.selected(s.get(StorageRepository, "r1"), "prod1-media", "media.tar.gz") and s.scalars(select(ReplicationJob)).all()
        assert offsite.enqueue_snapshot(s, s.get(Snapshot, "snap1")) == []  # idempotent

from datetime import timedelta

import pytest
from conftest import login

from backup_center.core.config import SourceConfig
from backup_center.core.db import session_scope
from backup_center.models import Job, Source, StorageRepository
from backup_center.models.base import utcnow
from backup_center.providers.proc import CommandError
from backup_center.providers.rsync import runner as rsync
from backup_center.services import jobs as jobsvc
from backup_center.services import setup_check
from backup_center.worker import kinds
from backup_center.worker.context import JobContext


def run_preview(env, source, monkeypatch, listings, *, pg_ok=True):
    """Run the preview job against a fake source. `listings` maps (name, has_excludes) -> {path: (size, mtime)} or an exception."""
    def fake_list(ssh, d, should_cancel=None):
        v = listings[(d.name, bool(d.excludes))]
        if isinstance(v, Exception):
            raise v
        return v

    monkeypatch.setattr(rsync, "list_files", fake_list)
    monkeypatch.setattr(kinds, "restore_db_ready", lambda st: (True, "PostgreSQL 16.2"), raising=False)
    with session_scope() as s:
        job = jobsvc.enqueue(s, source.id, kind="source_preview", trigger="api", requested_by="t")
        job_id, rev = job.id, job.config_revision
    ctx = JobContext(job_id, "w1", env, source, rev)
    with session_scope() as s:
        s.get(Job, job_id).state = "PREFLIGHT"
    kinds.run_source_preview(ctx)
    with session_scope() as s:
        s.get(Job, job_id).state = "COMPLETED"
        s.get(Job, job_id).finished_at = utcnow()
        return s.get(Job, job_id).result


def dir_names(source):
    return [d.name for d in source.directories]


@pytest.fixture()
def dirsource(source):
    return SourceConfig.model_validate({**source.model_dump(), "postgresql": None, "directories": [{"name": "media", "remote_path": "/srv/media", "excludes": ["*"]}]})


def test_preview_catches_excludes_that_remove_everything(env, dirsource, monkeypatch):
    res = run_preview(env, dirsource, monkeypatch, {("media", True): {}, ("media", False): {"a.jpg": (10, "1"), "b.jpg": (20, "1")}})
    assert res["ok"] is False
    assert [i["code"] for i in res["issues"]] == ["excludes_remove_everything"]
    assert res["directories"][0]["files"] == 0 and res["directories"][0]["excluded_files"] == 2


def test_preview_reports_contents_and_hidden_files(env, dirsource, monkeypatch):
    files = {f"photos/{i}.jpg": (100, "1") for i in range(3)} | {"notes.txt": (5, "1")}
    res = run_preview(env, dirsource, monkeypatch, {("media", True): files, ("media", False): files | {"cache/x": (50, "1")}})
    d = res["directories"][0]
    assert res["ok"] is True and d["files"] == 4 and d["excluded_files"] == 1 and d["excluded_bytes"] == 50
    assert d["top_level"][0] == {"name": "photos", "files": 3}


def test_preview_catches_wrong_path_and_empty_directory(env, dirsource, monkeypatch):
    res = run_preview(env, dirsource, monkeypatch, {("media", True): CommandError("remote directory /srv/media does not exist or is unreadable", None)})
    assert res["ok"] is False and res["issues"][0]["code"] == "directory_unreadable"
    cfg = SourceConfig.model_validate({**dirsource.model_dump(), "directories": [{"name": "media", "remote_path": "/srv/media"}]})
    res = run_preview(env, cfg, monkeypatch, {("media", False): {}})
    assert res["ok"] is True and res["issues"][0]["code"] == "empty_source"  # a note: empty on a first run is allowed but visible


def test_preview_enforces_directory_expectations(env, dirsource, monkeypatch):
    cfg = SourceConfig.model_validate({**dirsource.model_dump(), "directories": [{"name": "media", "remote_path": "/srv/media", "expectations": {"required_paths": ["uploads"], "min_files": 5}}]})
    res = run_preview(env, cfg, monkeypatch, {("media", False): {"a": (1, "1")}})
    assert res["ok"] is False and {i["code"] for i in res["issues"]} == {"below_min_files", "missing_required_path"}


def _setup(client, source):
    return client.get(f"/api/v1/sources/{source.id}/setup", headers=login(client, "admin")).json()


def test_setup_status_flags_unconfirmed_coverage_and_single_host(client, source):
    issues = {i["code"] for i in _setup(client, source)["issues"]}
    assert issues == {"coverage_unconfirmed", "no_offsite"}


def test_confirm_requires_a_clean_preview_of_the_current_revision(client, source, env):
    admin = login(client, "admin")
    assert client.post(f"/api/v1/sources/{source.id}/coverage/confirm", headers=admin).status_code == 409
    with session_scope() as s:
        s.add(Job(id="pv1", source_id=source.id, kind="source_preview", state="COMPLETED", config_revision=1, finished_at=utcnow(), result={"ok": False, "issues": []}))
    assert client.post(f"/api/v1/sources/{source.id}/coverage/confirm", headers=admin).status_code == 409  # preview had errors
    with session_scope() as s:
        s.get(Job, "pv1").result = {"ok": True, "issues": []}
    assert client.post(f"/api/v1/sources/{source.id}/coverage/confirm", headers=admin).status_code == 200
    assert "coverage_unconfirmed" not in {i["code"] for i in _setup(client, source)["issues"]}
    with session_scope() as s:  # editing the source invalidates both the preview and the confirmation
        src = s.get(Source, source.id)
        src.revision += 1
    now = _setup(client, source)
    assert now["preview"]["stale"] is True and "coverage_unconfirmed" in {i["code"] for i in now["issues"]}
    assert client.post(f"/api/v1/sources/{source.id}/coverage/confirm", headers=login(client, "viewer")).status_code == 403


def test_preview_endpoint_queues_a_job(client, source):
    r = client.post(f"/api/v1/sources/{source.id}/preview", headers=login(client, "operator" if False else "op"))
    assert r.status_code == 202 and r.json()["kind"] == "source_preview"


def test_offsite_issues_in_setup_status(client, source):
    with session_scope() as s:
        s.add(StorageRepository(name="a", provider="aws", bucket="b", region="us-east-1", enabled=True, assignments={source.id: ["*"]}))
        s.add(StorageRepository(name="old", provider="aws", bucket="b2", region="us-east-1", enabled=True, assignments={source.id: ["*"]}, last_checked_at=utcnow() - timedelta(days=40)))
    codes = [i["code"] for i in _setup(client, source)["issues"]]
    assert "no_offsite" not in codes and "offsite_untested" in codes and "offsite_test_old" in codes


def test_dashboard_lists_setup_issues(client, source):
    d = client.get("/api/v1/dashboard", headers=login(client, "admin")).json()
    assert set(d["sources"][0]["setup_issues"]) == {"coverage_unconfirmed", "no_offsite"}


def test_storage_health_detects_missing_marker_and_shared_disk(client, env):
    admin = login(client, "admin")
    h = client.get("/api/v1/storage/health", headers=admin).json()
    codes = {w["code"] for w in h["warnings"]}
    assert {"shared_disk", "metadata_unprotected", "single_host", "escrow"} <= codes and h["ok"] is True
    assert {loc["name"] for loc in h["locations"]} >= {"metadata (data)", "verified", "repositories"}
    (env.verified_dir / ".backup-center-marker").unlink()  # the volume was replaced by an empty mount
    h = client.get("/api/v1/storage/health", headers=admin).json()
    assert h["ok"] is False and any(w["code"] == "no_marker" and "verified" in w["message"] for w in h["warnings"])


def test_maintenance_window(env):
    from datetime import UTC, datetime

    from backup_center.core.config import Settings

    def at(h):
        return datetime(2026, 1, 1, h, 30, tzinfo=UTC)

    st = Settings(timezone="UTC", maintenance_window="01:00-05:00")
    assert setup_check.in_maintenance_window(st, at(2)) and not setup_check.in_maintenance_window(st, at(12))
    wrap = Settings(timezone="UTC", maintenance_window="22:00-04:00")
    assert setup_check.in_maintenance_window(wrap, at(23)) and setup_check.in_maintenance_window(wrap, at(3)) and not setup_check.in_maintenance_window(wrap, at(12))
    assert setup_check.in_maintenance_window(Settings(timezone="UTC"), at(12))  # no window configured: always
    assert setup_check.in_maintenance_window(Settings(timezone="UTC", maintenance_window="garbage"), at(12))  # malformed never blocks maintenance


def test_scheduler_defers_prune_and_full_checks_outside_the_window(source, monkeypatch):
    from backup_center.core import config
    from backup_center.scheduler.service import Scheduler

    with session_scope() as s:
        s.add(Job(id="b1", source_id=source.id, kind="backup", trigger="scheduled", state="COMPLETED", finished_at=utcnow(), created_at=utcnow()))
    monkeypatch.setenv("BC_MAINTENANCE_WINDOW", "03:00-03:01")
    monkeypatch.setattr("backup_center.scheduler.service.in_maintenance_window", lambda st, now: False)
    config.reset_settings_cache()
    Scheduler().maintenance()
    with session_scope() as s:
        assert s.query(Job).filter(Job.kind == "retention").count() == 0
    monkeypatch.setattr("backup_center.scheduler.service.in_maintenance_window", lambda st, now: True)
    Scheduler().maintenance()
    with session_scope() as s:
        assert s.query(Job).filter(Job.kind == "retention").count() == 1


def test_required_setup_is_opt_in_and_gates_protected(client, source, monkeypatch):
    from backup_center.core import config
    from backup_center.models import Snapshot

    admin = login(client, "admin")
    with session_scope() as s:
        s.add(Snapshot(source_id=source.id, job_id="p1", created_at=utcnow(), storage_mode="filesystem", verified_path="x", logical_size=1, verification={"restore_test_status": "passed"}))
    prot = lambda: client.get("/api/v1/dashboard", headers=admin).json()["sources"][0]["protection"]  # noqa: E731
    assert prot() == "protected"  # default: setup items are advisory and nothing changes for existing sources
    monkeypatch.setenv("BC_REQUIRE_SETUP_FOR_PROTECTED", "true")
    config.reset_settings_cache()
    assert prot() == "unproven"  # coverage never confirmed
    with session_scope() as s:
        s.add(Job(id="pvx", source_id=source.id, kind="source_preview", state="COMPLETED", config_revision=1, finished_at=utcnow(), result={"ok": True, "issues": []}))
    assert client.post(f"/api/v1/sources/{source.id}/coverage/confirm", headers=admin).status_code == 200
    assert prot() == "protected"  # no offsite repository is a legitimate single-host setup: it does not block
    with session_scope() as s:
        s.add(StorageRepository(name="never-tested", provider="aws", bucket="b", region="us-east-1", enabled=True, assignments={source.id: ["*"]}))
    assert prot() == "unproven"  # an assigned offsite target nobody ever tested does

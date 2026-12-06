"""Feature-level integration tests on the real demo stack: API-created sources, tunnel mode, consistency hooks,
connection test job, webhook notifications (+ de-duplication) and scheduled execution."""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta

import pytest
from conftest import (
    ROOT,
    TERMINAL,
    api,
    backup_root,
    bc,
    dc,
    job_info,
    prod,
    run_backup,
    set_fault,
    wait_for,
)


def _secret(name: str) -> str:
    return (ROOT / "secrets" / "sources" / name).read_text()


def create_source(sid: str, *, pg_mode: str = "host", consistency: dict | None = None, enabled: bool = True) -> None:
    cfg = {
        "id": sid, "name": f"API source {sid}", "enabled": enabled,
        "ssh": {"host": "demo-prod", "port": 22, "username": "backup-reader", "connect_timeout": 15},
        "postgresql": {"mode": pg_mode, "host": "127.0.0.1", "port": 5432, "username": "backup_user", "databases": [{"name": "bookdb", "required_tables": ["public.books"], "min_row_counts": {"public.books": 3000}}], "backup_globals": True},
        "directories": [{"name": "media", "remote_path": "/var/www/application/media/", "symlinks": "preserve_safe"}],
        "schedule": {"enabled": False, "times": ["03:00"], "timezone": "Asia/Tehran"},
    }  # fmt: skip
    if consistency:
        cfg["consistency"] = consistency
    body = {"config": cfg, "private_key": _secret("demo_ssh_key"), "known_hosts": _secret("demo_known_hosts"), "postgres_password": _secret("demo_pg_password")}
    code, resp = api("POST", "/sources", body)
    assert code == 201, resp
    assert "PRIVATE KEY" not in json.dumps(resp) and _secret("demo_pg_password").strip() not in json.dumps(resp)


def run_source(sid: str) -> tuple[str, str]:
    out = bc("run", "--source", sid, "--no-wait", check=True).stdout
    jid = out.split("job ")[1].split(" ")[0]
    return jid, wait_for(jid, TERMINAL, timeout=400)


@pytest.fixture()
def api_source():
    sid = "api-created"
    code, _ = api("GET", f"/sources/{sid}")
    if code == 404:
        create_source(sid)
    yield sid


def test_connection_test_job_via_api_validates_ssh_db_paths_and_tools(api_source):
    code, job = api("POST", f"/sources/{api_source}/test")
    assert code == 202
    assert wait_for(job["id"], TERMINAL, timeout=120) == "COMPLETED", job_info(job["id"])
    checks = {c["name"]: c for c in job_info(job["id"])["result"]["checks"]}
    assert checks["ssh authentication + host key"]["ok"] and checks["database bookdb"]["ok"] and checks["directory media"]["ok"]
    assert any(n.startswith("remote tool: pg_dump") for n in checks)
    code, src = api("GET", f"/sources/{api_source}")
    assert src["health"] == "ok"


def test_unknown_host_key_is_rejected_for_api_created_source():
    sid = "api-badkey"
    exists = api("GET", f"/sources/{sid}")[0] == 200
    other = "demo-prod ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C0okWfnQXBSeKEWr"
    cfg = {"id": sid, "name": "bad", "enabled": True, "ssh": {"host": "demo-prod", "username": "backup-reader"}, "directories": [{"name": "media", "remote_path": "/var/www/application/media/"}], "schedule": {"enabled": False}}
    if not exists:
        code, resp = api("POST", "/sources", {"config": cfg, "private_key": _secret("demo_ssh_key"), "known_hosts": other})
        assert code == 201, resp
    code, job = api("POST", f"/sources/{sid}/test")
    assert wait_for(job["id"], TERMINAL, timeout=120) == "FAILED"
    assert "host key" in json.dumps(job_info(job["id"])["error"]).lower() or "verification failed" in json.dumps(job_info(job["id"])["error"]).lower()


def test_tunnel_mode_backup_and_restore_test(api_source):
    sid = "api-tunnel"
    if api("GET", f"/sources/{sid}")[0] == 404:
        create_source(sid, pg_mode="tunnel")
    jid, state = run_source(sid)
    assert state in ("COMPLETED", "COMPLETED_WITH_WARNINGS"), job_info(jid)
    res = {r["name"]: r for r in job_info(jid)["result"]["resources"]}
    assert (res["bookdb"]["sha256"], res["bookdb"]["archive"], res["bookdb"]["restore"]) == ("passed",) * 3


def test_write_freeze_hooks_run_and_always_unfreeze():
    sid = "api-freeze"
    if api("GET", f"/sources/{sid}")[0] == 404:
        create_source(sid, consistency={"mode": "write_freeze", "freeze_command": ["/usr/local/bin/demo-freeze"], "unfreeze_command": ["/usr/local/bin/demo-unfreeze"]})
    prod("rm", "-f", "/var/tmp/demo-hook.log")
    jid, state = run_source(sid)
    assert state in ("COMPLETED", "COMPLETED_WITH_WARNINGS"), job_info(jid)
    log = prod("cat", "/var/tmp/demo-hook.log").stdout.split()
    assert log[0] == "freeze" and "unfreeze" in log
    code, snaps = api("GET", f"/snapshots?source_id={sid}")
    assert snaps["items"][0]["consistency_mode"] == "write_freeze"
    report = api("GET", f"/snapshots/{snaps['items'][0]['id']}/report")[1]
    assert "frozen" in report["consistency"]["guarantees"]
    # even when the job fails verification, production must be unfrozen again
    prod("rm", "-f", "/var/tmp/demo-hook.log")
    set_fault("corrupt_dump")
    jid, state = run_source(sid)
    assert state == "QUARANTINED"
    assert prod("cat", "/var/tmp/demo-hook.log").stdout.split().count("unfreeze") == 1


def test_webhook_notifications_with_deduplication():
    dc("exec", "-d", "demo-prod", "python3", "/demo/webhook_sink.py", check=False)
    time.sleep(2)
    prod("rm", "-f", "/tmp/webhook.log")
    bc("admin", "clear-alerts", check=True)  # de-duplication state from earlier tests must not mask this scenario
    cfg = {"events": {"checksum_mismatch": True, "backup_success": True}, "dedup_window_minutes": 60, "providers": {"webhook": {"enabled": True, "url": "http://demo-prod:9000/hook"}}, "secrets": {"webhook_secret": "wh-secret-123"}}
    assert api("PUT", "/notifications", cfg)[0] == 200
    try:
        run_backup()
        for _ in range(2):  # two identical failures inside the dedup window -> one notification
            set_fault("corrupt_dump")
            assert run_backup()[1] == "QUARANTINED"
        time.sleep(2)
        events = [json.loads(line) for line in prod("cat", "/tmp/webhook.log").stdout.splitlines()]
        kinds = [e["body"]["event"] for e in events]
        assert kinds.count("checksum_mismatch") == 1, kinds
        assert "backup_success" in kinds
        assert all(e["secret"] == "wh-secret-123" for e in events)
        body = json.dumps(events)
        assert "PGPASSWORD" not in body
    finally:
        api("PUT", "/notifications", {"providers": {"webhook": {"enabled": False}}})


def test_scheduled_run_fires_once_and_survives_scheduler_restart():
    """Runs last: a completed scheduled backup also triggers the post-backup retention job."""
    now = datetime.now(UTC) + timedelta(minutes=1)
    hhmm = now.strftime("%H:%M")
    code, resp = api("PUT", "/schedules/production-01", {"enabled": True, "times": [hhmm], "timezone": "UTC", "misfire_policy": "run_once"})
    assert code == 200, resp
    try:
        dc("restart", "scheduler")  # restart while the next run is pending: the persisted next_run_at must survive
        deadline = time.time() + 240
        job = None
        while time.time() < deadline and job is None:
            code, jobs = api("GET", "/jobs?trigger=scheduled&source_id=production-01&page_size=5")
            job = next((j for j in jobs["items"] if j["kind"] == "backup"), None)
            time.sleep(3)
        assert job, "scheduled job was not created"
        assert wait_for(job["id"], TERMINAL, timeout=400) in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
        dc("restart", "scheduler")
        time.sleep(40)
        code, jobs = api("GET", "/jobs?trigger=scheduled&kind=backup&source_id=production-01&page_size=50")
        assert len(jobs["items"]) == 1, "restarting the scheduler must not duplicate the execution"
    finally:
        api("PUT", "/schedules/production-01", {"enabled": False, "times": ["03:00"], "timezone": "Asia/Tehran", "misfire_policy": "run_once"})
        assert backup_root().exists()

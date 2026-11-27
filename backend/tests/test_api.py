import json

import pytest
from conftest import SRC_YAML, login

from backup_center.core.db import session_scope
from backup_center.models import AuditLog

NOPATHS = {**SRC_YAML, "ssh": {k: v for k, v in SRC_YAML["ssh"].items() if "path" not in k}}


def test_requires_authentication(client):
    for path in ("/api/v1/dashboard", "/api/v1/jobs", "/api/v1/sources", "/api/v1/snapshots", "/api/v1/storage", "/api/v1/audit"):
        r = client.get(path)
        assert r.status_code == 401, path
        assert r.json()["error"]["code"] == "unauthenticated" and r.json()["error"]["correlation_id"]
    assert client.get("/api/v1/health").status_code == 200


def test_login_rate_limit_and_audit(client):
    for _ in range(5):
        assert client.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong"}).status_code == 401
    assert client.post("/api/v1/auth/login", json={"username": "admin", "password": "correct-horse-battery"}).status_code == 429
    with session_scope() as s:
        assert s.query(AuditLog).filter(AuditLog.action == "auth.login_failed").count() == 5


def test_cookie_flags_and_csrf(client):
    r = client.post("/api/v1/auth/login", json={"username": "admin", "password": "correct-horse-battery"})
    c = r.headers["set-cookie"].lower()
    assert "httponly" in c and "samesite=strict" in c
    body = {"config": {**SRC_YAML, "ssh": {k: v for k, v in SRC_YAML["ssh"].items() if "path" not in k}}}
    assert client.post("/api/v1/sources", json=body).status_code == 403  # no CSRF header
    assert client.post("/api/v1/sources", json=body, headers={"X-CSRF-Token": "nope"}).status_code == 403


def test_role_enforcement(client):
    viewer = login(client, "viewer")
    assert client.get("/api/v1/jobs").status_code == 200
    assert client.post("/api/v1/sources/x/run", headers=viewer).status_code == 403
    assert client.post("/api/v1/sources", json={"config": SRC_YAML}, headers=viewer).status_code == 403
    assert client.get("/api/v1/audit").status_code == 403
    assert client.get("/api/v1/users").status_code == 403
    client.cookies.clear()
    op = login(client, "op")
    assert client.post("/api/v1/sources/missing/run", headers=op).status_code == 404  # allowed, but source unknown
    assert client.post("/api/v1/sources", json={"config": SRC_YAML}, headers=op).status_code == 403
    assert client.post("/api/v1/storage/retention/apply", json={"confirm": True}, headers=op).status_code == 403
    client.cookies.clear()
    admin = login(client, "admin")
    assert client.get("/api/v1/audit", headers=admin).status_code == 200


def test_source_lifecycle_and_secrets_never_returned(client, tmp_path, env):
    admin = login(client, "admin")
    key = __import__("subprocess").run(["ssh-keygen", "-t", "ed25519", "-N", "", "-f", str(tmp_path / "k"), "-q"], check=False)
    if key.returncode != 0:
        pytest.skip("ssh-keygen unavailable")
    priv = (tmp_path / "k").read_text()
    body = {"config": NOPATHS, "private_key": priv, "known_hosts": "prod.example.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIFakeKeyFakeKeyFakeKeyFakeKeyFakeKeyFakeKey", "postgres_password": "hunter2-super-secret"}
    r = client.post("/api/v1/sources", json=body, headers=admin)
    assert r.status_code == 201, r.text
    txt = r.text
    assert "hunter2" not in txt and "OPENSSH PRIVATE KEY" not in txt
    assert r.json()["secrets"] == {"private_key_present": True, "known_hosts_present": True, "postgres_password_present": True}
    got = client.get("/api/v1/sources/prod-test", headers=admin).text
    assert "hunter2" not in got and "OPENSSH PRIVATE KEY" not in got
    import os
    import stat

    path = r.json()["config"]["ssh"]["private_key_path"]
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o600
    # update bumps the revision, keeps the stored key
    cfg = {**SRC_YAML, "name": "Renamed"}
    r2 = client.put("/api/v1/sources/prod-test", json={"config": cfg}, headers=admin)
    assert r2.status_code == 200 and r2.json()["revision"] == 2 and r2.json()["secrets"]["private_key_present"]
    # manual run: queued once, second is a conflict
    assert client.post("/api/v1/sources/prod-test/run", headers=admin).status_code == 202
    assert client.post("/api/v1/sources/prod-test/run", headers=admin).status_code == 409
    jobs = client.get("/api/v1/jobs", headers=admin).json()
    assert jobs["total"] == 1 and jobs["items"][0]["state"] == "QUEUED"
    # cancel + detail
    jid = jobs["items"][0]["id"]
    assert client.post(f"/api/v1/jobs/{jid}/cancel", headers=admin).json()["state"] == "CANCELLED"
    d = client.get(f"/api/v1/jobs/{jid}", headers=admin).json()
    assert [t["to"] for t in d["transitions"]] == ["QUEUED", "CANCELLED"] and d["eta_seconds"] is None
    assert client.delete("/api/v1/sources/prod-test", headers=admin).status_code == 409  # has history


def test_api_cannot_point_secret_paths_at_arbitrary_files(client):
    admin = login(client, "admin")
    cfg = {**SRC_YAML, "ssh": {**SRC_YAML["ssh"], "private_key_path": "/etc/passwd"}}
    assert client.post("/api/v1/sources", json={"config": cfg}, headers=admin).status_code == 422
    pg = {**NOPATHS, "postgresql": {**SRC_YAML["postgresql"], "password_file": "/run/secrets/restic_password"}}
    assert client.post("/api/v1/sources", json={"config": pg}, headers=admin).status_code == 422


def test_invalid_source_rejected_with_details(client):
    admin = login(client, "admin")
    bad = {**SRC_YAML, "ssh": {**SRC_YAML["ssh"], "host": "-oProxyCommand=x"}}
    r = client.post("/api/v1/sources", json={"config": bad}, headers=admin)
    assert r.status_code == 422


def test_sse_replay_from_last_event_id(client, source):
    from backup_center.core.db import session_scope
    from backup_center.services import jobs as jobsvc

    admin = login(client, "admin")
    with session_scope() as s:
        jid = jobsvc.enqueue(s, source.id).id
        jobsvc.request_cancel(s, jid)
    for i in range(3):
        jobsvc.log_event(jid, "INFO", f"line {i}")
    full = client.get(f"/api/v1/jobs/{jid}/events", headers=admin).text
    assert "line 0" in full and "line 2" in full and "event: end" in full
    log_ids = {}
    for block in full.split("\n\n"):
        if "event: log" in block:
            lid = int([x for x in block.splitlines() if x.startswith("id:")][0].split(":")[1])
            log_ids[json.loads([x for x in block.splitlines() if x.startswith("data:")][0][5:])["message"]] = lid
    replay = client.get(f"/api/v1/jobs/{jid}/events", headers={**admin, "Last-Event-ID": str(log_ids["line 1"])}).text
    assert "line 2" in replay and "line 0" not in replay and "line 1" not in replay
    logs = client.get(f"/api/v1/jobs/{jid}/logs?level=INFO&q=line%201", headers=admin).json()
    assert [x["message"] for x in logs["items"]] == ["line 1"]


def test_download_only_manifest_files(client, source, env):
    admin = login(client, "admin")
    r = client.get("/api/v1/snapshots/nope/download?path=x", headers=admin)
    assert r.status_code == 404


def test_dashboard_never_green_without_snapshot(client, source):
    admin = login(client, "admin")
    d = client.get("/api/v1/dashboard", headers=admin).json()
    assert d["sources"][0]["protection"] == "unprotected" and d["sources"][0]["restore_test_status"] == "not_tested"
    assert any(a["key"] == "worker" for a in d["alerts"])  # no heartbeat yet

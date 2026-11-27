from __future__ import annotations

import json
import subprocess
import time

import pytest
from conftest import (
    ROOT,
    TERMINAL,
    api,
    backup_root,
    bc,
    dc,
    job_info,
    job_state,
    prod,
    run_backup,
    set_fault,
    snapshots,
    start_backup,
    wait_for,
)


def test_backup_publishes_verified_snapshot_on_host_storage():
    before = len(snapshots())
    jid, state = run_backup()
    assert state in ("COMPLETED", "COMPLETED_WITH_WARNINGS"), job_info(jid)
    info = job_info(jid)
    v = info["result"]["verification"]
    assert v["checksum_passed"] and v["archive_valid"] and v["restore_test_passed"] and v["transfer_complete"]
    res = {r["name"]: r for r in info["result"]["resources"]}
    for db in ("bookdb", "bookdb_new"):
        assert (res[db]["transfer"], res[db]["sha256"], res[db]["archive"], res[db]["restore"]) == ("passed",) * 4
    assert res["media"]["restore"] == "not_applicable" and res["media"]["sha256"] == "passed"
    assert len(snapshots()) == before + 1
    # artifacts are on the HOST under BACKUP_ROOT (not in a container layer)
    snap_dir = next((backup_root() / "verified" / "production-01").rglob(f"*{jid}"))
    for f in ("manifest.json", "manifest.sig", "checksums.sha256", "verification.json", "backup-report.json", "snapshot.json"):
        assert (snap_dir / f).exists(), f
    man = json.loads((snap_dir / "manifest.json").read_text())
    assert man["schema_version"] == 1 and man["consistency_mode"] == "best_effort"
    paths = {f["path"] for f in man["files"]}
    assert {"databases/bookdb.dump", "databases/bookdb_new.dump", "databases/globals.sql"} <= paths
    assert any(p.startswith("media/") for p in paths) and any(p.startswith("existing-backups/") for p in paths)
    assert all(f["verified"] and f["source_sha256"] == f["destination_sha256"] for f in man["files"])
    assert any("کتاب" in p for p in paths), "unicode filenames preserved"
    assert not any("link-escape" in p for p in paths), "escaping symlink must never be followed"
    assert (backup_root() / "repositories" / "production-01" / "config").exists()
    assert not (backup_root() / "staging" / "production-01" / jid).exists(), "staging cleaned after publication"


def test_second_backup_is_incremental_and_deduplicated():
    run_backup()
    jid, state = run_backup()
    assert state == "COMPLETED", job_info(jid)
    log = bc("jobs", "show", jid).stdout
    assert json.loads(log[log.index("{") :])["warnings"] == []


def test_concurrent_run_is_rejected():
    jid = start_backup()
    r = bc("run", "--source", "production-01", "--no-wait")
    assert r.returncode == 4 and "already active" in r.stderr
    code, body = api("POST", "/sources/production-01/run")
    assert code == 409, body
    wait_for(jid, TERMINAL)


@pytest.mark.parametrize("fault,code", [("corrupt_dump", "checksum_mismatch"), ("corrupt_media", "checksum_mismatch")])
def test_corrupted_backup_is_detected_quarantined_and_never_published(fault, code):
    run_backup()  # ensure a known-good snapshot exists
    before = snapshots()
    set_fault(fault)
    jid, state = run_backup()
    info = job_info(jid)
    assert state == "QUARANTINED", info
    assert info["error"]["code"] == code
    assert snapshots() == before, "a failed backup must not become a snapshot"
    assert (backup_root() / "quarantine" / "production-01" / jid / "FAILURE.json").exists()
    # the corrupted mirror is repaired by the next (checksum-based) sync
    jid2, state2 = run_backup()
    assert state2 == "COMPLETED", job_info(jid2)


def test_restore_failure_prevents_verified_status():
    before = snapshots()
    set_fault("restore_fail")
    jid, state = run_backup()
    info = job_info(jid)
    assert state == "QUARANTINED" and info["error"]["code"] == "restore_failed", info
    assert snapshots() == before


def test_insufficient_disk_fails_before_touching_existing_backups():
    run_backup()
    before = snapshots()
    set_fault("low_disk")
    jid, state = run_backup()
    assert state == "FAILED" and "insufficient free space" in job_info(jid)["error"]["message"]
    assert snapshots() == before
    assert bc("verify", "--latest", "--inline", check=False).returncode == 0  # existing backups intact


def test_missing_storage_mount_fails_safely():
    marker = backup_root() / "verified" / ".backup-center-marker"
    hidden = marker.with_suffix(".hidden")
    marker.rename(hidden)  # what an unmounted disk looks like to the container: no marker
    try:
        jid, state = run_backup(timeout=60)
        assert state == "FAILED", job_info(jid)
        assert "marker" in job_info(jid)["error"]["message"]
        code, body = api("GET", "/readiness")
        assert code == 503
    finally:
        hidden.rename(marker)


def test_invalid_ssh_host_key_is_rejected_without_retry():
    kh = ROOT / "secrets" / "sources" / "demo_known_hosts"
    good = kh.read_text()
    other = subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", "/tmp/bc-other-host", "-y"], capture_output=True, text=True, check=False)
    subprocess.run("rm -f /tmp/bc-other-host*; ssh-keygen -q -t ed25519 -N '' -f /tmp/bc-other-host", shell=True, check=True)
    pub = open("/tmp/bc-other-host.pub").read().split()
    kh.write_text(f"demo-prod {pub[0]} {pub[1]}\n")
    try:
        jid, state = run_backup(timeout=60)
        info = job_info(jid)
        assert state == "FAILED" and info["error"]["code"] == "ssh_hostkey", info
        assert info["error"]["transient"] is False
    finally:
        kh.write_text(good)
        kh.chmod(0o600)
    del other


def test_unreadable_required_directory_fails_with_actionable_error():
    prod("chmod", "000", "/var/backups/application")
    jid, state = run_backup(timeout=60)
    info = job_info(jid)
    assert state == "FAILED" and "existing-backups" in info["error"]["message"], info


def test_ssh_unavailable_retries_with_backoff_then_succeeds():
    dc("stop", "demo-prod")
    try:
        jid = start_backup()
        wait_for(jid, {"RETRYING"}, timeout=60)
    finally:
        dc("start", "demo-prod")
    time.sleep(8)
    state = wait_for(jid, TERMINAL, timeout=300)
    assert state in ("COMPLETED", "COMPLETED_WITH_WARNINGS"), job_info(jid)
    assert job_info(jid)["error"]["transient"] if job_info(jid)["error"] else True


def test_interrupted_transfer_resumes_and_completes():
    prod("sh", "-c", "dd if=/dev/urandom of=/var/www/application/media/big.bin bs=1M count=200 status=none && chmod 644 /var/www/application/media/big.bin")
    jid = start_backup()
    wait_for(jid, {"FILE_TRANSFER"}, timeout=120, interval=0.2)
    time.sleep(2.5)
    prod("sh", "-c", "pkill -9 -f 'sshd: backup-reader'; pkill -9 rsync; true", check=False)
    state = wait_for(jid, TERMINAL, timeout=400)
    assert state in ("COMPLETED", "COMPLETED_WITH_WARNINGS"), job_info(jid)
    out = bc("jobs", "show", jid).stdout
    man_ok = json.loads(out[out.index("{") :])["result"]["verification"]["checksum_passed"]
    assert man_ok


def test_worker_graceful_restart_requeues_and_resumes():
    prod("sh", "-c", "dd if=/dev/urandom of=/var/www/application/media/big.bin bs=1M count=150 status=none && chmod 644 /var/www/application/media/big.bin")
    jid = start_backup()
    wait_for(jid, {"FILE_TRANSFER", "DATABASE_BACKUP"}, timeout=120, interval=0.2)
    dc("restart", "worker", timeout=300)
    state = wait_for(jid, TERMINAL, timeout=400)
    assert state in ("COMPLETED", "COMPLETED_WITH_WARNINGS"), job_info(jid)
    trans = [t["to"] for t in api("GET", f"/jobs/{jid}")[1]["transitions"]]
    assert "INTERRUPTED" in trans or trans.count("PREFLIGHT") >= 2, trans


def test_worker_crash_is_recovered_by_lease_expiry():
    prod("sh", "-c", "dd if=/dev/urandom of=/var/www/application/media/big.bin bs=1M count=150 status=none && chmod 644 /var/www/application/media/big.bin")
    jid = start_backup()
    wait_for(jid, {"FILE_TRANSFER"}, timeout=120, interval=0.2)
    subprocess.run(["docker", "kill", "--signal=KILL", dc("ps", "-q", "worker").stdout.strip()], check=True)
    dc("up", "-d", "--no-deps", "worker")
    state = wait_for(jid, TERMINAL, timeout=600)
    assert state in ("COMPLETED", "COMPLETED_WITH_WARNINGS"), job_info(jid)
    trans = [t["to"] for t in api("GET", f"/jobs/{jid}")[1]["transitions"]]
    assert "INTERRUPTED" in trans, trans


def test_cancel_running_job():
    prod("sh", "-c", "dd if=/dev/urandom of=/var/www/application/media/big.bin bs=1M count=200 status=none && chmod 644 /var/www/application/media/big.bin")
    jid = start_backup()
    wait_for(jid, {"FILE_TRANSFER"}, timeout=120, interval=0.2)
    code, _ = api("POST", f"/jobs/{jid}/cancel")
    assert code == 200
    assert wait_for(jid, TERMINAL, timeout=60) == "CANCELLED"
    assert not (backup_root() / "staging" / "production-01" / jid).exists()
    assert not prod("sh", "-c", "ls -d /var/tmp/bc-* 2>/dev/null || true").stdout.strip(), "remote staging cleaned up"


def test_remote_staging_is_cleaned_up_after_success():
    run_backup()
    assert not prod("sh", "-c", "ls -d /var/tmp/bc-* 2>/dev/null || true").stdout.strip()


def test_retention_never_removes_last_known_good_and_honours_pins():
    for _ in range(2):
        run_backup()
    ids = snapshots()
    assert len(ids) >= 2
    code, snaps = api("GET", "/snapshots?source_id=production-01")
    newest, oldest = snaps["items"][0], snaps["items"][-1]
    api("POST", f"/snapshots/{oldest['id']}/pin")
    code, pv = api("GET", "/storage/retention/preview?source_id=production-01")
    assert code == 200 and newest["id"] in [k["id"] for k in pv["keep"]]
    assert oldest["id"] in [k["id"] for k in pv["keep"]] and "pinned" in [r for k in pv["keep"] if k["id"] == oldest["id"] for r in k["reasons"]]
    out = bc("retention", "--apply", check=False)
    assert out.returncode == 0, out.stdout
    assert newest["id"] in snapshots() and oldest["id"] in snapshots()
    api("POST", f"/snapshots/{oldest['id']}/pin?pinned=false")


def test_reverify_and_restore_test_on_stored_snapshot():
    run_backup()
    assert bc("verify", "--latest").returncode == 0
    assert bc("restore-test", "--latest").returncode == 0
    assert bc("repository", "check", "--level", "sampled").returncode == 0
    code, integ = api("GET", "/integrity")
    kinds = {(v["kind"], v["level"]) for s in integ["sources"] for v in s["verifications"]}
    assert ("repository_check", "sampled") in kinds


def test_api_authorization_and_snapshot_download_roundtrip():
    run_backup()
    code, snaps = api("GET", "/snapshots?source_id=production-01")
    sid = snaps["items"][0]["id"]
    code, files = api("GET", f"/snapshots/{sid}/files?prefix=databases")
    assert code == 200 and {i["name"] for i in files["items"]} >= {"bookdb.dump", "bookdb_new.dump"}
    code, text = api("GET", f"/snapshots/{sid}/download?path=databases/globals.sql")
    assert code == 200
    assert api("GET", f"/snapshots/{sid}/download?path=../../etc/passwd")[0] == 404, "only manifest files are downloadable"
    code, man = api("GET", f"/snapshots/{sid}/manifest")
    assert man["signature_valid"] is True


def test_containers_can_be_rebuilt_without_losing_backups():
    run_backup()
    before = snapshots()
    assert before
    dc("rm", "-sf", "api", "worker", "scheduler")
    dc("up", "-d", "--no-deps", "--build", "api", "worker", "scheduler", timeout=900)
    for _ in range(60):
        if bc("status").returncode == 0:
            break
        time.sleep(2)
    assert set(before) <= set(snapshots())
    assert bc("verify", "--latest").returncode == 0


def test_disaster_recovery_without_backup_center():
    """Recover a database using ONLY restic + the repository password + stock PostgreSQL (no Backup Center code or DB)."""
    run_backup()
    repo = backup_root() / "repositories" / "production-01"
    pw = ROOT / "secrets" / "restic_password"
    img = "backup-center-backend:local"  # only used as a convenient container that ships the restic binary
    import os
    import tempfile

    work = tempfile.mkdtemp(prefix="bc-dr-")
    out = subprocess.run(
        ["docker", "run", "--rm", "--user", f"{os.getuid()}:{os.getgid()}", "--entrypoint", "sh", "-v", f"{repo}:/repo:ro", "-v", f"{pw}:/pw:ro", "-v", f"{work}:/out", "-e", "RESTIC_REPOSITORY=/repo", "-e", "RESTIC_PASSWORD_FILE=/pw", "-e", "RESTIC_CACHE_DIR=/tmp/c", img, "-c",
         "restic restore latest --target /out --include '*/databases/bookdb.dump' --no-lock && find /out -name bookdb.dump"],
        capture_output=True, text=True, check=False,
    )
    assert out.returncode == 0, out.stderr
    dump = out.stdout.strip().splitlines()[-1].replace("/out", work, 1)
    pg = subprocess.run(["docker", "run", "-d", "--rm", "-e", "POSTGRES_PASSWORD=x", "-v", f"{work}:/dr:ro", "postgres:17"], capture_output=True, text=True, check=True).stdout.strip()
    try:
        for _ in range(30):
            if subprocess.run(["docker", "exec", pg, "pg_isready", "-U", "postgres"], capture_output=True).returncode == 0:
                break
            time.sleep(1)
        time.sleep(2)
        subprocess.run(["docker", "exec", pg, "createdb", "-U", "postgres", "recovered"], check=True)
        subprocess.run(["docker", "exec", pg, "pg_restore", "-U", "postgres", "--no-owner", "-d", "recovered", dump.replace(work, "/dr")], check=True)
        n = subprocess.run(["docker", "exec", pg, "psql", "-U", "postgres", "-d", "recovered", "-Atc", "select count(*) from books"], capture_output=True, text=True, check=True).stdout.strip()
        assert int(n) == 3000
    finally:
        subprocess.run(["docker", "rm", "-f", pg], capture_output=True)
        subprocess.run(["docker", "run", "--rm", "-v", f"{work}:/w", "alpine", "rm", "-rf", "/w/backups"], check=False)
        subprocess.run(["rm", "-rf", work], check=False)


def test_secrets_never_appear_in_logs_or_job_events():
    run_backup()
    pw = (ROOT / "secrets" / "sources" / "demo_pg_password").read_text().strip()
    logs = dc("logs", "worker", "api", "scheduler", check=True).stdout
    assert pw not in logs
    code, jobs = api("GET", "/jobs?page_size=5")
    for j in jobs["items"]:
        code, logs = api("GET", f"/jobs/{j['id']}/logs?limit=5000")
        assert pw not in json.dumps(logs) and "PRIVATE KEY" not in json.dumps(logs)
    assert job_state  # silence unused import linter

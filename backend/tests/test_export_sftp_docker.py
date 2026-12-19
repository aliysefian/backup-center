# ruff: noqa: F811
"""Backup Center against a REAL restricted sshd (BC_DOCKER_TESTS=1): the production side is the real toolkit installed by its real installer in a
disposable container; the central side uses the real SftpClient, strict host-key checking and the real stage engine. Exports are produced on the host with
real PostgreSQL containers and copied into the container the way the toolkit publishes them (root-owned, read-only for the export user).
Never run against production."""

from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from backup_center.core.config import SourceConfig, get_settings
from backup_center.core.db import session_scope
from backup_center.models import ExportCatalog, ExportStatus, Job, Snapshot
from backup_center.providers.application import runner as app_runner
from backup_center.providers.export import sftp as sftpmod
from backup_center.providers.proc import run
from backup_center.services import jobs as jobsvc
from backup_center.services.sources import upsert_source
from backup_center.worker.context import JobContext

TOOLKIT = Path(__file__).resolve().parents[2] / "tools" / "backup-export"
sys.path.insert(0, str(TOOLKIT))
sys.path.insert(0, str(TOOLKIT / "tests"))
from bexport import config as bxconfig  # noqa: E402
from bexport import runner as bxrunner  # noqa: E402
from test_ssh_security_docker import box, dx, tree_digest  # noqa: E402,F401,F811  (the container fixture is shared with the toolkit security tests)

pytestmark = pytest.mark.skipif(os.environ.get("BC_DOCKER_TESTS") != "1", reason="set BC_DOCKER_TESTS=1")
PG = os.environ.get("BC_TEST_PG_IMAGE", "postgres:16-alpine")


@pytest.fixture()
def central(box, env, monkeypatch):
    from backup_center.core import config

    monkeypatch.setenv("BC_STORAGE_MODE", "filesystem")
    config.reset_settings_cache()

    def make(export_source_id: str, provider: str, sid: str, *, known_hosts: Path | None = None, **app) -> SourceConfig:
        cfg = SourceConfig.model_validate({"id": sid, "name": sid, "ssh": {"host": box["ip"], "username": "backup-export", "private_key_path": str(box["key"]), "known_hosts_path": str(known_hosts or box["kh"]), "mode": "read_only_export", "connect_timeout": 10},
                                           "application": {"type": "export_import", "export_source_id": export_source_id, "export_provider": provider, "server_id": "sec-test", "stage_retry_attempts": 3, "stage_retry_base_seconds": 1, **app}})  # fmt: skip
        with session_scope() as s:
            upsert_source(s, cfg, "t")
        return cfg

    return make


def claim(cfg, kind="backup"):
    with session_scope() as s:
        jid = jobsvc.enqueue(s, cfg.id, kind=kind).id
    assert jobsvc.claim_next("w1") == jid
    return JobContext(jid, "w1", get_settings(), cfg, 1)


def finish(ctx):
    with session_scope() as s:
        s.get(Job, ctx.job_id).state = "COMPLETED"


def copy_into(box, host_dir: Path, rel: str) -> None:
    """Publishes a host-produced export in the container exactly as the toolkit would have: root-owned, directories 755, files 644."""
    dest = f"/var/lib/backup-export/sftp-root/exports/{rel}"
    subprocess.run(["docker", "exec", box["ct"], "mkdir", "-p", str(Path(dest).parent)], check=True, capture_output=True)  # noqa: S603, S607
    subprocess.run(["docker", "cp", str(host_dir), f"{box['ct']}:{dest}"], check=True, capture_output=True)  # noqa: S603, S607
    dx(box["ct"], "chown -R root:backup-export /var/lib/backup-export/sftp-root/exports && find /var/lib/backup-export/sftp-root/exports -type d -exec chmod 750 {} + && find /var/lib/backup-export/sftp-root/exports -type f -exec chmod 640 {} +")


def host_cfg(tmp: Path, **sections):
    raw = {"version": 1, "server_id": "sec-test", "export": {"directory": str(tmp / "sftp-root" / "exports"), "staging_directory": str(tmp / "staging"), "state_directory": str(tmp / "state"), "credentials_directory": str(tmp / "cred")}, **sections}
    return bxconfig.parse(raw)


def test_real_sftp_import_of_the_installed_toolkit_export_leaves_the_server_untouched(box, central):
    cfg = central("media", "files", "real-media")
    before = tree_digest(box)
    ctx = claim(cfg, "connection_test")
    from backup_center.worker import kinds

    kinds.local_checks = lambda *a, **k: []  # restic / restore-db belong to the central host, not to this test
    assert kinds.run_connection_test(ctx) == "COMPLETED"
    finish(ctx)
    with session_scope() as s:
        st = s.get(ExportStatus, cfg.id)
        assert st.last_connect_ok is True and st.host_key_state == "ok" and any(x["id"] == "media" for x in st.inventory["sources"])
    ctx = claim(cfg)
    final = app_runner.execute_application_backup(ctx)
    finish(ctx)
    assert final in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
    with session_scope() as s:
        snap = s.scalar(select(Snapshot).where(Snapshot.source_id == cfg.id))
        assert snap.consistency_class == "LIVE_FILE_COPY" and snap.verification_class == "STRUCTURE_VERIFIED" and snap.application["export_id"] == box["eid"]
        assert s.scalar(select(ExportCatalog.state).where(ExportCatalog.source_id == cfg.id)) == "imported"
    assert tree_digest(box) == before  # nothing on the production server changed
    ctx2 = claim(cfg)
    assert app_runner.execute_application_backup(ctx2) == "COMPLETED"  # nothing new: no duplicate
    finish(ctx2)
    with session_scope() as s:
        assert len(s.scalars(select(Snapshot).where(Snapshot.source_id == cfg.id)).all()) == 1


def test_a_different_host_key_stops_the_import_and_is_recorded_as_a_security_event(box, central, tmp_path):
    bad = tmp_path / "kh"
    fake = tmp_path / "fake"
    run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(fake)], timeout=20)
    pub = fake.with_suffix(".pub").read_text().split()
    bad.write_text(f"{box['ip']} {pub[0]} {pub[1]}\n")
    cfg = central("media", "files", "real-badkey", known_hosts=bad)
    from backup_center.backup.pipeline import PermanentFailure

    ctx = claim(cfg)
    with pytest.raises(PermanentFailure) as e:
        app_runner.execute_application_backup(ctx)
    assert e.value.code == "ssh_hostkey"
    with session_scope() as s:
        assert s.get(ExportStatus, cfg.id).host_key_state == "mismatch" and not s.scalars(select(Snapshot).where(Snapshot.source_id == cfg.id)).all()


def start_pg(name: str) -> None:
    subprocess.run(["docker", "run", "-d", "--name", name, "--label", "com.docker.compose.project=sport", "--label", "com.docker.compose.service=postgres", "-e", "POSTGRES_USER=sport", "-e", "POSTGRES_PASSWORD=pw", "-e", "POSTGRES_DB=sport_db", PG], check=True, capture_output=True)  # noqa: S603, S607
    for _ in range(90):
        if subprocess.run(["docker", "exec", name, "pg_isready", "-U", "sport"], capture_output=True).returncode == 0:  # noqa: S603, S607
            time.sleep(1)
            if subprocess.run(["docker", "exec", name, "pg_isready", "-U", "sport"], capture_output=True).returncode == 0:  # noqa: S603, S607
                return
        time.sleep(1)
    raise RuntimeError("postgres not ready")


def test_scenario_a_real_postgresql_exports_are_imported_verified_and_restorable(box, central, tmp_path):
    if subprocess.run(["docker", "image", "inspect", PG], capture_output=True).returncode:  # noqa: S603, S607
        pytest.skip(f"{PG} not present")
    name = f"bxit-pg-{uuid.uuid4().hex[:6]}"
    start_pg(name)
    try:
        for sql in ("CREATE TABLE t(id int); INSERT INTO t SELECT generate_series(1,300);",):
            subprocess.run(["docker", "exec", "-i", name, "psql", "-U", "sport", "-d", "sport_db", "-c", sql], check=True, capture_output=True)  # noqa: S603, S607
        subprocess.run(["docker", "exec", name, "createdb", "-U", "sport", "second"], check=True, capture_output=True)  # noqa: S603, S607
        h = host_cfg(tmp_path, postgresql={"instances": [{"id": "sport-db", "deployment": "docker-compose", "project": "sport", "service": "postgres", "username": "sport", "databases": ["sport_db", "second"], "globals_backup": True}]})
        eid = bxrunner.run_source(h, "sport-db", wait_for_slot=30)
        copy_into(box, h.export_dir / "postgresql" / "sport-db", "postgresql/sport-db")
        cfg = central("sport-db", "postgresql_logical", "real-pg")
        before = tree_digest(box)
        ctx = claim(cfg)
        final = app_runner.execute_application_backup(ctx)
        finish(ctx)
        assert final in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
        with session_scope() as s:
            snap = s.scalar(select(Snapshot).where(Snapshot.source_id == cfg.id))
            assert snap.consistency_class == "DATABASE_LOGICAL" and snap.verification_class == "STRUCTURE_VERIFIED" and snap.application["export_id"] == eid
            sid = snap.id
        from backup_center.verification import manifest as mf

        data, ok = mf.load_and_verify(get_settings().verified_dir / snap.verified_path)
        assert ok and {d["name"] for d in data["databases"]} == {"sport_db", "second"} and all(d["state"] == "backed_up" and d["sha256"] for d in data["databases"])
        assert data["export"]["producer_consistency"]["cross_database_atomic"] is False and (get_settings().verified_dir / snap.verified_path / "postgresql" / "sport_db.dump").is_file()
        assert tree_digest(box) == before
        # Level 4: the isolated restore verification works on an imported export exactly as on a centrally generated backup
        rdb = f"bxit-rdb-{uuid.uuid4().hex[:6]}"
        subprocess.run(["docker", "run", "-d", "--name", rdb, "-e", "POSTGRES_USER=restore_admin", "-e", "POSTGRES_PASSWORD=rdb-pw", "-p", "127.0.0.1::5432", PG], check=True, capture_output=True)  # noqa: S603, S607
        try:
            for _ in range(60):
                if subprocess.run(["docker", "exec", rdb, "pg_isready", "-U", "restore_admin"], capture_output=True).returncode == 0:  # noqa: S603, S607
                    break
                time.sleep(1)
            time.sleep(2)
            port = subprocess.run(["docker", "port", rdb, "5432/tcp"], capture_output=True, text=True).stdout.strip().split(":")[-1]  # noqa: S603, S607
            pwf = tmp_path / "rdb_pw"
            pwf.write_text("rdb-pw")
            mp = pytest.MonkeyPatch()
            for k, v in (("BC_RESTORE_DB_HOST", "127.0.0.1"), ("BC_RESTORE_DB_PORT", port), ("BC_RESTORE_DB_PASSWORD_FILE", str(pwf))):
                mp.setenv(k, v)
            from backup_center.core import config as _config

            _config.reset_settings_cache()
            try:
                from backup_center.models import Verification
                from backup_center.services import application as appsvc
                from backup_center.worker import kinds

                with session_scope() as s:
                    jid = jobsvc.enqueue(s, cfg.id, kind="app_restore_test", params={"snapshot_id": sid}).id
                jobsvc.claim_next("w")
                assert kinds.run_app_restore_test(JobContext(jid, "w", get_settings(), cfg, 1)) == "COMPLETED"
                with session_scope() as s:
                    sn = s.get(Snapshot, sid)
                    assert sn.verification_class == "RESTORE_VERIFIED"
                    v = s.scalars(select(Verification).where(Verification.snapshot_id == sid, Verification.kind == "app_restore_test")).one()
                    assert v.status == "passed" and sorted(v.details["restored_databases"]) == ["second", "sport_db"] and v.details["global_objects_restored"] is False
                    rep = appsvc.recovery_readiness(s, get_settings(), sn)
                names = {c["name"]: c for c in rep["checks"]}
                assert names["restore verification (level 4)"]["ok"] is True and names["point-in-time recovery"]["ok"] is False and "Read-only Backup Export" in rep["source"]
            finally:
                mp.undo()
                _config.reset_settings_cache()
        finally:
            subprocess.run(["docker", "rm", "-f", "-v", rdb], capture_output=True)  # noqa: S603, S607
        # the imported dump restores into a second throw-away PostgreSQL
        r = f"bxit-restore-{uuid.uuid4().hex[:6]}"
        start_pg(r)
        try:
            subprocess.run(["docker", "exec", r, "createdb", "-U", "sport", "sport_db2"], check=True, capture_output=True)  # noqa: S603, S607
            dump = get_settings().verified_dir / snap.verified_path / "postgresql" / "sport_db.dump"
            p = subprocess.run(["docker", "exec", "-i", r, "pg_restore", "-U", "sport", "-d", "sport_db2", "--no-owner", "--exit-on-error"], input=dump.read_bytes(), capture_output=True)  # noqa: S603, S607
            assert p.returncode == 0, p.stderr.decode()[-300:]
            out = subprocess.run(["docker", "exec", r, "psql", "-U", "sport", "-d", "sport_db2", "-tAc", "select count(*) from t"], capture_output=True, text=True).stdout.strip()  # noqa: S603, S607
            assert out == "300"
        finally:
            subprocess.run(["docker", "rm", "-f", "-v", r], capture_output=True)  # noqa: S603, S607
        assert sid
    finally:
        subprocess.run(["docker", "rm", "-f", "-v", name], capture_output=True)  # noqa: S603, S607


def test_scenario_c_a_killed_sftp_transfer_resumes_with_reget_and_the_result_is_identical(box, central, tmp_path, monkeypatch):
    media = tmp_path / "app" / "big"
    media.mkdir(parents=True)
    (media / "blob.bin").write_bytes(os.urandom(24_000_000))
    h = host_cfg(tmp_path, files={"sources": [{"id": "bigmedia", "path": str(media)}]})
    eid = bxrunner.run_source(h, "bigmedia", wait_for_slot=30)
    copy_into(box, h.export_dir / "files" / "bigmedia", "files/bigmedia")
    cfg = central("bigmedia", "files", "real-big")
    monkeypatch.setattr(app_runner, "_bwlimit", lambda ctx: 3000)  # ~3 MB/s so the transfer can be interrupted
    procs: list[subprocess.Popen] = []
    real_popen = sftpmod.subprocess.Popen

    def recording(*a, **k):
        p = real_popen(*a, **k)
        procs.append(p)
        return p

    monkeypatch.setattr(sftpmod.subprocess, "Popen", recording)
    gets: list[str] = []
    orig = sftpmod.SftpClient.download

    def spying(self, remote, local, **k):
        gets.append(f"{Path(local).name}:{Path(local).stat().st_size if Path(local).exists() else 0}")
        return orig(self, remote, local, **k)

    monkeypatch.setattr(sftpmod.SftpClient, "download", spying)
    killed = threading.Event()

    def killer():
        end = time.monotonic() + 60
        while time.monotonic() < end and not killed.is_set():
            part = next(iter((get_settings().staging_dir / cfg.id).rglob(".sftp-partial/*")), None) if (get_settings().staging_dir / cfg.id).exists() else None
            if part and part.stat().st_size > 3_000_000 and procs:
                procs[-1].kill()  # the connection dies in the middle of the transfer
                killed.set()
                return
            time.sleep(0.1)

    t = threading.Thread(target=killer)
    t.start()
    ctx = claim(cfg)
    final = app_runner.execute_application_backup(ctx)
    t.join()
    finish(ctx)
    assert killed.is_set() and final in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
    sizes = [int(g.split(":")[1]) for g in gets if g.startswith("bigmedia")]
    assert len(sizes) >= 2 and sizes[0] == 0 and sizes[1] > 0  # the second attempt continued the partial file instead of starting over
    with session_scope() as s:
        snap = s.scalar(select(Snapshot).where(Snapshot.source_id == cfg.id))
        assert snap and snap.application["export_id"] == eid
    out = get_settings().verified_dir / snap.verified_path / "app" / "bigmedia.tar.gz"
    import hashlib

    assert hashlib.sha256(out.read_bytes()).hexdigest() == __import__("json").loads((h.export_dir / "files" / "bigmedia" / eid / "manifest.json").read_text())["artifacts"][0]["sha256"]

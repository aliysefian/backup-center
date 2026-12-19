"""Read-only Backup Export, central side. The production side is the REAL toolkit (tools/backup-export) writing real exports into a directory; a
stand-in for the SFTP transport serves that directory (the real sshd/SFTP path is covered by tools/backup-export/tests and test_export_sftp_docker.py).
Backup Center must import each completed export exactly once, never run a command on the host, and never alter anything remote."""

from __future__ import annotations

import json
import shutil
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from backup_center.backup.pipeline import IntegrityFailure, PermanentFailure, TransientFailure
from backup_center.core.config import SourceConfig, get_settings
from backup_center.core.db import session_scope
from backup_center.models import ExportCatalog, ExportStatus, Job, Snapshot
from backup_center.providers.application import runner as app_runner
from backup_center.providers.export import manifest as mf
from backup_center.providers.export import sftp as sftpmod
from backup_center.providers.export.sftp import HostKeyMismatch, RemoteMissing, SftpClient
from backup_center.providers.proc import CommandError
from backup_center.providers.ssh.client import ReadOnlyModeError, SSHClient, rsh_command
from backup_center.services import export as exportsvc
from backup_center.services import jobs as jobsvc
from backup_center.services.sources import upsert_source
from backup_center.worker.context import JobContext

TOOLKIT = Path(__file__).resolve().parents[2] / "tools" / "backup-export"
sys.path.insert(0, str(TOOLKIT))
from bexport import config as bxconfig  # noqa: E402
from bexport import runner as bxrunner  # noqa: E402


class Remote:
    """The production server's export directory, served through the SFTP client interface. Counts calls; can inject faults."""

    def __init__(self, root: Path):
        self.root = root
        self.downloads: list[tuple[str, int]] = []  # (path, bytes already present when the download started)
        self.fail_after: int | None = None  # interrupt the next download after this many bytes
        self.fail_times = 0
        self.connection_error: BaseException | None = None
        self.listed = 0

    def _p(self, remote: str) -> Path:
        sftpmod.check_path(remote)
        return self.root / remote[len("/exports/"):] if remote != "/exports" else self.root

    def ls(self, path, *, timeout=60):
        if self.connection_error:
            raise self.connection_error
        self.listed += 1
        p = self._p(path)
        if not p.is_dir():
            raise RemoteMissing("no such file")
        return [sftpmod.Entry(c.name, c.stat().st_size if c.is_file() else 0, c.is_dir()) for c in sorted(p.iterdir()) if not c.name.startswith(".")]

    def stat_size(self, path):
        if self.connection_error:
            raise self.connection_error
        p = self._p(path)
        if not p.is_file():
            raise RemoteMissing("no such file")
        return p.stat().st_size

    def read_small(self, path, max_bytes, *, timeout=60):
        size = self.stat_size(path)
        if size > max_bytes:
            raise ValueError(f"{path} is {size} bytes (limit {max_bytes})")
        return self._p(path).read_bytes()

    def download(self, remote, local, *, expect_size, on_progress=None, bwlimit_kbps=None, timeout=None):
        if self.connection_error:
            raise self.connection_error
        src = self._p(remote)
        local.parent.mkdir(parents=True, exist_ok=True)
        have = local.stat().st_size if local.exists() else 0
        if have > expect_size:
            local.unlink()
            have = 0
        self.downloads.append((remote, have))
        data = src.read_bytes()
        if self.fail_times > 0 and self.fail_after is not None:
            self.fail_times -= 1
            with open(local, "ab") as f:
                f.write(data[have : have + self.fail_after])
            raise CommandError("sftp failed (exit 255): Connection closed", transient=True)
        with open(local, "ab") as f:
            f.write(data[have:])
        if on_progress:
            on_progress(local.stat().st_size)


@pytest.fixture()
def remote(tmp_path, monkeypatch, env):
    from backup_center.core import config

    monkeypatch.setenv("BC_STORAGE_MODE", "filesystem")
    config.reset_settings_cache()
    r = Remote(tmp_path / "sftp-root" / "exports")
    r.root.mkdir(parents=True)
    for name in ("ls", "stat_size", "read_small", "download"):
        monkeypatch.setattr(SftpClient, name, lambda self, *a, _n=name, **k: getattr(r, _n)(*a, **k))

    def no_shell(*a, **k):
        raise AssertionError("a remote command channel was used in read-only export mode")

    monkeypatch.setattr(SSHClient, "_argv", no_shell)
    monkeypatch.setattr(app_runner.rsync, "pull_files", no_shell)
    return r


@pytest.fixture()
def producer(tmp_path):
    """The real toolkit, producing real exports of a media directory into the stand-in's root."""
    media = tmp_path / "app" / "media"
    media.mkdir(parents=True)
    (media / "a.txt").write_text("hello")
    raw = {"version": 1, "server_id": "prod-1", "export": {"directory": str(tmp_path / "sftp-root" / "exports"), "staging_directory": str(tmp_path / "staging"), "state_directory": str(tmp_path / "state"),
           "credentials_directory": str(tmp_path / "cred")}, "files": {"sources": [{"id": "media", "path": str(media)}]}}  # fmt: skip
    cfg = bxconfig.parse(raw)
    n = {"i": 0}

    def make() -> str:
        n["i"] += 1
        (media / f"f{n['i']}.txt").write_text("x" * (100 * n["i"]))
        time.sleep(1.05)  # export ids carry a one-second timestamp: keep them ordered
        return bxrunner.run_source(cfg, "media", wait_for_slot=5)

    return {"cfg": cfg, "make": make, "dir": tmp_path / "sftp-root" / "exports" / "files" / "media", "media": media}


def make_source(tmp_path, **app) -> SourceConfig:
    base = {"type": "export_import", "export_source_id": "media", "export_provider": "files", "server_id": "prod-1", "stage_retry_attempts": 2, "stage_retry_base_seconds": 1}
    cfg = SourceConfig.model_validate({"id": "prod1-media", "name": "prod1 media", "ssh": {"host": "prod.example.com", "username": "backup-export", "private_key_path": str(tmp_path / "k"), "known_hosts_path": str(tmp_path / "kh"), "mode": "read_only_export"},
                                       "application": {**base, **app}})  # fmt: skip
    with session_scope() as s:
        upsert_source(s, cfg, "t")
    return cfg


def claim(cfg, trigger: str = "scheduled"):
    with session_scope() as s:
        jid = jobsvc.enqueue(s, cfg.id, trigger=trigger).id
    assert jobsvc.claim_next("w1") == jid
    return JobContext(jid, "w1", get_settings(), cfg, 1)


def run_import(cfg) -> tuple[str, JobContext]:
    ctx = claim(cfg)
    final = app_runner.execute_application_backup(ctx)
    with session_scope() as s:
        job = s.get(Job, ctx.job_id)
        job.state = "COMPLETED"  # the worker would do this: frees the one-active-job slot for the next import
    return final, ctx


def snaps(source_id="prod1-media"):
    with session_scope() as s:
        return [(x.id, x.created_at, x.consistency_class, x.verification_class, x.application, x.verified_path) for x in s.scalars(select(Snapshot).where(Snapshot.source_id == source_id).order_by(Snapshot.created_at))]


def catalog(source_id="prod1-media"):
    with session_scope() as s:
        return {r.export_id: (r.state, r.error_code, r.snapshot_id) for r in s.scalars(select(ExportCatalog).where(ExportCatalog.source_id == source_id))}


# ------------------------------------------------------------------------------------------------ the happy path
def test_import_of_a_published_export_is_one_ordinary_snapshot_and_runs_no_remote_command(env, remote, producer, tmp_path):
    eid = producer["make"]()
    cfg = make_source(tmp_path)
    final, ctx = run_import(cfg)
    assert final in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
    [(sid, created, cons, ver, app, path)] = snaps()
    assert cons == "LIVE_FILE_COPY" and ver == "STRUCTURE_VERIFIED" and app["provider"] == "export_import" and app["export_provider"] == "files" and app["export_id"] == eid
    m = json.loads((producer["dir"] / eid / "manifest.json").read_text())
    done = datetime.fromisoformat(m["completed_at"].replace("Z", "+00:00"))
    assert abs((created.replace(tzinfo=UTC) - done).total_seconds()) < 2  # the snapshot is dated when the DATA was produced, not when it was imported
    payload = get_settings().verified_dir / path
    data, ok = __import__("backup_center.verification.manifest", fromlist=["x"]).load_and_verify(payload)
    assert ok and data["provider"] == "export_import" and data["export"]["export_id"] == eid and data["export"]["toolkit_version"] and data["read_only_export"] is True
    assert data["remote_generation_runs"] == 0  # Backup Center generated nothing
    art = m["artifacts"][0]
    assert any(f["source_sha256"] == art["sha256"] and f["verified"] for f in data["files"] if f["path"].endswith(art["name"]))
    assert catalog() == {eid: ("imported", None, sid)}
    assert all((producer["dir"] / eid / a["name"]).is_file() for a in m["artifacts"])  # the remote export is untouched
    # a second run finds nothing new: no duplicate snapshot
    final2, _ = run_import(cfg)
    assert final2 == "COMPLETED" and len(snaps()) == 1


def test_scenario_b_backup_center_offline_every_missed_export_is_imported_exactly_once_in_order(env, remote, producer, tmp_path):
    ids = [producer["make"]() for _ in range(3)]  # produced while Backup Center was down
    cfg = make_source(tmp_path)
    for _ in range(3):
        run_import(cfg)
        with session_scope() as s:
            exportsvc.enqueue_pending_imports(s)  # what the scheduler tick does between jobs
            # the scheduler enqueued the next import: take it so the loop below runs it
            queued = s.scalars(select(Job).where(Job.source_id == cfg.id, Job.state == "QUEUED")).all()
            for j in queued:
                s.delete(j)
    assert [c[2] for c in snaps()] == ["LIVE_FILE_COPY"] * 3
    assert sorted(catalog()) == sorted(ids) and {v[0] for v in catalog().values()} == {"imported"}
    created = [x[1] for x in snaps()]
    assert created == sorted(created)  # chronological
    assert len({x[0] for x in snaps()}) == 3
    final, _ = run_import(cfg)
    assert final == "COMPLETED" and len(snaps()) == 3  # nothing imported twice


def test_the_scheduler_enqueues_pending_imports_only_when_nothing_is_running(env, remote, producer, tmp_path):
    producer["make"](), producer["make"]()
    cfg = make_source(tmp_path)
    with session_scope() as s:
        assert exportsvc.enqueue_pending_imports(s) == []  # nothing discovered yet
    run_import(cfg)
    with session_scope() as s:
        assert exportsvc.enqueue_pending_imports(s) == [cfg.id]
    with session_scope() as s:
        assert exportsvc.enqueue_pending_imports(s) == []  # a job is already queued


# ------------------------------------------------------------------------------------------------ recovery
def test_scenario_c_interrupted_download_resumes_and_nothing_is_generated_again(env, remote, producer, tmp_path):
    # a larger artifact so the interruption happens mid-file
    (producer["media"] / "big.bin").write_bytes(__import__("os").urandom(300_000))
    eid = producer["make"]()
    cfg = make_source(tmp_path)
    remote.fail_after, remote.fail_times = 50_000, 1
    final, ctx = run_import(cfg)
    assert final in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
    pulls = [d for d in remote.downloads if d[0].endswith("media.tar.gz")]
    assert len(pulls) == 2 and pulls[0][1] == 0 and pulls[1][1] > 0  # the second attempt CONTINUED the partial file
    assert catalog()[eid][0] == "imported" and len(snaps()) == 1
    assert len(list((producer["dir"]).iterdir())) == 1  # the producer did not run again


def test_worker_restart_after_a_transient_failure_continues_the_same_export(env, remote, producer, tmp_path):
    (producer["media"] / "big.bin").write_bytes(__import__("os").urandom(200_000))
    eid = producer["make"]()
    cfg = make_source(tmp_path, stage_retry_attempts=1)
    remote.fail_after, remote.fail_times = 40_000, 5
    ctx = claim(cfg)
    with pytest.raises(TransientFailure):
        app_runner.execute_application_backup(ctx)
    assert catalog()[eid][0] == "discovered"  # interrupted, not failed: still pending
    remote.fail_times = 0
    ctx2 = JobContext(ctx.job_id, "w2", get_settings(), cfg, 1)  # a new worker picks the same job up
    final = app_runner.execute_application_backup(ctx2)
    assert final in ("COMPLETED", "COMPLETED_WITH_WARNINGS") and len(snaps()) == 1 and catalog()[eid][0] == "imported"


def test_connection_failure_is_transient_and_hostkey_mismatch_is_permanent(env, remote, producer, tmp_path):
    producer["make"]()
    cfg = make_source(tmp_path)
    remote.connection_error = CommandError("sftp failed (exit 255): Connection timed out", transient=True)
    with pytest.raises(TransientFailure):
        run_import(cfg)
    with session_scope() as s:
        st = s.get(ExportStatus, cfg.id)
        assert st.last_connect_ok is False and st.host_key_state == "unknown"
        for j in s.scalars(select(Job)).all():
            j.state = "FAILED"
    remote.connection_error = HostKeyMismatch("SSH host key verification failed")
    with pytest.raises(PermanentFailure) as e:
        run_import(cfg)
    assert e.value.code == "ssh_hostkey"
    with session_scope() as s:
        assert s.get(ExportStatus, cfg.id).host_key_state == "mismatch"
    assert not snaps()


# ------------------------------------------------------------------------------------------------ hostile or inconsistent remote state
def test_a_published_export_that_changes_is_refused_not_merged(env, remote, producer, tmp_path):
    eid = producer["make"]()
    cfg = make_source(tmp_path)
    with session_scope() as s:  # discovery sees the manifest
        exportsvc.refresh_catalog(s, cfg.id, cfg, SftpClient(cfg.ssh))
    mpath = producer["dir"] / eid / "manifest.json"
    doc = json.loads(mpath.read_text())
    doc["warnings"] = ["tampered"]
    mpath.write_text(json.dumps(doc))
    with pytest.raises(PermanentFailure) as e:
        run_import(cfg)
    assert e.value.code == "export_changed" and not snaps()
    assert catalog()[eid][0] == "failed"


def test_an_artifact_whose_size_differs_from_the_manifest_is_never_downloaded(env, remote, producer, tmp_path):
    eid = producer["make"]()
    cfg = make_source(tmp_path)
    art = producer["dir"] / eid / "media.tar.gz"
    art.write_bytes(art.read_bytes() + b"extra")
    with pytest.raises(PermanentFailure) as e:
        run_import(cfg)
    assert e.value.code == "export_changed" and not remote.downloads


def test_same_size_corruption_is_caught_by_the_checksum_and_nothing_is_published(env, remote, producer, tmp_path):
    eid = producer["make"]()
    cfg = make_source(tmp_path)
    art = producer["dir"] / eid / "media.tar.gz"
    b = bytearray(art.read_bytes())
    b[len(b) // 2] ^= 0xFF
    art.write_bytes(bytes(b))
    with pytest.raises((IntegrityFailure, PermanentFailure)):
        run_import(cfg)
    assert not snaps() and catalog()[eid][0] == "failed"


def test_an_export_removed_by_local_retention_before_import_is_reported_expired(env, remote, producer, tmp_path):
    eid = producer["make"]()
    cfg = make_source(tmp_path)
    with session_scope() as s:
        exportsvc.refresh_catalog(s, cfg.id, cfg, SftpClient(cfg.ssh))
    shutil.rmtree(producer["dir"] / eid)
    final, _ = run_import(cfg)  # the refresh at the start of the job marks it expired: nothing left to import
    assert final == "COMPLETED" and catalog()[eid][0] == "expired" and catalog()[eid][1] == "remote_artifact_expired" and not snaps()


def test_expiry_in_the_middle_of_the_transfer_is_explicit(env, remote, producer, tmp_path, monkeypatch):
    eid = producer["make"]()
    cfg = make_source(tmp_path)
    orig = remote.stat_size
    calls = {"n": 0}

    def vanishing(path):
        calls["n"] += 1
        if path.endswith("media.tar.gz") and calls["n"] > 1:
            shutil.rmtree(producer["dir"] / eid, ignore_errors=True)
        return orig(path)

    monkeypatch.setattr(remote, "stat_size", vanishing)
    with pytest.raises(PermanentFailure) as e:
        run_import(cfg)
    assert e.value.code == "export_expired" and catalog()[eid][0] == "expired"


@pytest.mark.parametrize("mutate,code", [
    (lambda d: d.update(schema_version=2), "manifest_schema"),
    (lambda d: d.update(status="partial"), "manifest_invalid"),
    (lambda d: d.update(server_id="someone-else"), "manifest_mismatch"),
    (lambda d: d.update(source_id="other"), "manifest_mismatch"),
    (lambda d: d["artifacts"][0].update(name="../../etc/passwd"), "manifest_invalid"),
    (lambda d: d["artifacts"][0].update(name="a/b"), "manifest_invalid"),
    (lambda d: d["artifacts"][0].update(size_bytes=-1), "manifest_invalid"),
    (lambda d: d["artifacts"][0].update(size_bytes=10**15), "manifest_invalid"),
    (lambda d: d["artifacts"][0].update(sha256="zz"), "manifest_invalid"),
    (lambda d: d["artifacts"][0].update(kind="evil"), "manifest_invalid"),
    (lambda d: d.update(artifacts=d["artifacts"] * 2), "manifest_invalid"),
    (lambda d: d.update(artifacts=[]), "manifest_invalid"),
    (lambda d: d.update(completed_at="2999-01-01T00:00:00Z"), "manifest_invalid"),
    (lambda d: d.update(started_at="yesterday"), "manifest_invalid"),
    (lambda d: d.update(warnings=["x"] * 100), "manifest_invalid"),
    (lambda d: d.update(consistency={}), "manifest_invalid"),
    (lambda d: d.update(export_id="20260101T000000Z-zzzzzzzz"), "manifest_invalid"),
])
def test_hostile_manifests_are_rejected_and_never_imported(env, remote, producer, tmp_path, mutate, code):
    eid = producer["make"]()
    mpath = producer["dir"] / eid / "manifest.json"
    d = json.loads(mpath.read_text())
    mutate(d)
    mpath.write_text(json.dumps(d))
    cfg = make_source(tmp_path)
    final, _ = run_import(cfg)
    assert final == "COMPLETED" and not snaps()
    state, err, _ = catalog()[eid]
    assert state == "rejected" and err == code, (state, err)


def test_oversized_and_non_json_manifests_are_rejected(env, remote, producer, tmp_path):
    eid = producer["make"]()
    mpath = producer["dir"] / eid / "manifest.json"
    mpath.write_text("{" + '"x":"' + "A" * (2 << 20) + '"}')
    cfg = make_source(tmp_path, max_manifest_bytes=1 << 20)
    run_import(cfg)
    assert catalog()[eid][0] == "rejected"
    mpath.write_text("not json at all")
    with pytest.raises(mf.ManifestError):
        mf.parse(b"not json at all", max_bytes=1000)
    with pytest.raises(mf.ManifestError) as e:
        mf.parse(b"x" * 2000, max_bytes=1000)
    assert e.value.code == "manifest_too_large"


def test_directories_without_a_manifest_and_hidden_ones_are_not_exports(env, remote, producer, tmp_path):
    eid = producer["make"]()
    (producer["dir"] / "20260101T000000Z-deadbeef").mkdir()  # no manifest: still being written or broken
    (producer["dir"] / ".tmp-x").mkdir()
    (producer["dir"] / "not-an-export-id").mkdir()
    cfg = make_source(tmp_path)
    run_import(cfg)
    assert set(catalog()) == {eid}


def test_latest_only_policy_skips_older_exports(env, remote, producer, tmp_path):
    ids = [producer["make"]() for _ in range(3)]
    cfg = make_source(tmp_path, import_policy="latest_only")
    run_import(cfg)
    assert [catalog()[i][0] for i in sorted(ids)] == ["skipped", "skipped", "imported"]


def test_discovery_is_idempotent(env, remote, producer, tmp_path):
    producer["make"]()
    cfg = make_source(tmp_path)
    for _ in range(3):
        with session_scope() as s:
            exportsvc.refresh_catalog(s, cfg.id, cfg, SftpClient(cfg.ssh))
    assert len(catalog()) == 1


# ------------------------------------------------------------------------------------------------ the guard: there is no command channel
def test_no_remote_command_can_be_built_for_a_read_only_export_server(tmp_path):
    from backup_center.core.config import SSHConfig

    ssh = SSHConfig(host="prod.example.com", username="backup-export", private_key_path="/k", known_hosts_path="/kh", mode="read_only_export")
    with pytest.raises(ReadOnlyModeError):
        SSHClient(ssh).exec(["true"])
    with pytest.raises(ReadOnlyModeError):
        SSHClient(ssh).exec_shell("id")
    with pytest.raises(ReadOnlyModeError):
        SSHClient(ssh).check_connection()
    with pytest.raises(ReadOnlyModeError):
        rsh_command(ssh)


def test_configuration_cannot_mix_modes_or_use_hooks(tmp_path):
    base = {"id": "x", "name": "x", "ssh": {"host": "h.example.com", "username": "u", "private_key_path": "/k", "known_hosts_path": "/kh"}}
    with pytest.raises(ValueError, match="read_only_export"):
        SourceConfig.model_validate({**base, "application": {"type": "export_import", "export_source_id": "m", "export_provider": "files"}})  # mode defaults to ssh
    with pytest.raises(ValueError, match="only valid with an export_import"):
        SourceConfig.model_validate({**base, "ssh": {**base["ssh"], "mode": "read_only_export"}, "directories": [{"name": "d", "remote_path": "/srv/d"}]})
    with pytest.raises(ValueError, match="hooks"):
        SourceConfig.model_validate({**base, "ssh": {**base["ssh"], "mode": "read_only_export"}, "application": {"type": "export_import", "export_source_id": "m", "export_provider": "files", "hooks": {"before_backup": [{"name": "h", "argv": ["true"]}]}}})
    with pytest.raises(ValueError, match="go together"):
        SourceConfig.model_validate({**base, "ssh": {**base["ssh"], "mode": "read_only_export"}, "application": {"type": "export_import", "export_source_id": "m"}})


def test_sftp_paths_are_validated_before_use():
    for bad in ("/etc/passwd", "/exports/../etc", "/exports/a b", '/exports/a"; put x', "exports/x", "/exports/" + "a/" * 9):
        with pytest.raises(ValueError):
            sftpmod.check_path(bad)
    assert sftpmod.check_path("/exports/files/media/20260101T000000Z-deadbeef/manifest.json")


def test_the_sftp_client_only_ever_sends_read_commands(monkeypatch, tmp_path):
    """Records every command the client writes to the sftp batch channel while listing, reading and downloading."""

    from backup_center.core.config import SSHConfig

    sent: list[str] = []

    class Done:
        returncode, stderr = 0, ""
        stdout = "-rw-r--r--    1 0        0              12 Dec 19 01:00 manifest.json\ndrwxr-xr-x    2 0        0            4096 Dec 19 01:00 sub\n"

    def fake_run(argv, input=None, **k):  # noqa: A002
        sent.extend((input or "").splitlines())
        local = [x for x in (input or "").split() if x.startswith(str(tmp_path))]
        for p in local:
            Path(p).write_text("{}")
        return Done()

    class FakeProc:
        def __init__(self, argv, **k):
            self.returncode, self.stderr = 0, None
            self.stdin = type("S", (), {"write": lambda _s, t: sent.extend(t.splitlines()), "close": lambda _s: None})()

        def poll(self):
            return 0

        def kill(self):
            pass

    monkeypatch.setattr(sftpmod.subprocess, "run", fake_run)
    monkeypatch.setattr(sftpmod.subprocess, "Popen", FakeProc)
    c = SftpClient(SSHConfig(host="prod.example.com", username="backup-export", private_key_path="/k", known_hosts_path="/kh", mode="read_only_export"))
    c.ls("/exports/files")
    c.download("/exports/files/media/20260101T000000Z-deadbeef/media.tar.gz", tmp_path / "p", expect_size=0)
    (tmp_path / "p2").write_bytes(b"abc")
    c.download("/exports/files/media/20260101T000000Z-deadbeef/media.tar.gz", tmp_path / "p2", expect_size=100)
    assert sent and {line.split()[0] for line in sent if line.strip()} <= {"ls", "get", "reget"}, sent
    assert any(line.startswith("reget") for line in sent) and any(line.startswith("get ") for line in sent)
    argvs = []
    monkeypatch.setattr(sftpmod.subprocess, "run", lambda argv, **k: (argvs.append(argv), Done())[1])
    c.ls("/exports")
    a = argvs[0]
    assert a[0] == "sftp" and "StrictHostKeyChecking=yes" in a and "BatchMode=yes" in a and "-P" in a and "-p" not in a and "PasswordAuthentication=no" in a  # same strict options as the SSH client; no command argument
    assert a[-1] == "backup-export@prod.example.com" and a.count("--") == 1


# ------------------------------------------------------------------------------------------------ evaluation: reported vs observed vs imported
def test_unreachable_server_is_unknown_not_failed_and_overdue_needs_a_recent_successful_look(env, remote, producer, tmp_path):
    eid = producer["make"]()
    cfg = make_source(tmp_path)
    run_import(cfg)
    now = datetime.now(UTC)
    with session_scope() as s:
        ev = exportsvc.evaluate(s, cfg.id, cfg, now)
        assert ev.generation == "ok" and ev.importing == "idle" and ev.connection == "ok"
        later = now + timedelta(hours=60)
        assert exportsvc.evaluate(s, cfg.id, cfg, later).generation == "overdue"  # we looked recently and nothing new was published
        s.get(ExportStatus, cfg.id).last_connect_ok = False
        ev2 = exportsvc.evaluate(s, cfg.id, cfg, later)
        assert ev2.generation == "unknown" and ev2.connection == "failing"  # cannot tell: NOT 'production failed'
        s.get(ExportStatus, cfg.id).health = {"sources": [{"id": "media", "last_status": "failed", "last_failure_category": "pg_auth_failed", "last_success": None}]}
        s.get(ExportStatus, cfg.id).last_connect_ok = True
        assert exportsvc.evaluate(s, cfg.id, cfg, later).generation == "failed_reported"
    assert eid


def test_a_backlog_of_pending_exports_is_import_lag_not_a_production_failure(env, remote, producer, tmp_path):
    producer["make"]()
    cfg = make_source(tmp_path)
    with session_scope() as s:
        exportsvc.refresh_catalog(s, cfg.id, cfg, SftpClient(cfg.ssh))
        exportsvc.record_connection(s, cfg.id, None)
    with session_scope() as s:
        ev = exportsvc.evaluate(s, cfg.id, cfg, datetime.now(UTC) + timedelta(hours=3))
        assert ev.generation == "ok" and ev.importing == "lagging" and ev.pending == 1


# ------------------------------------------------------------------------------------------------ connection test
def test_connection_test_uses_sftp_only_and_records_the_observation(env, remote, producer, tmp_path, monkeypatch):
    from backup_center.worker import kinds

    monkeypatch.setattr(kinds, "local_checks", lambda *a, **k: [])  # restic / restore-db are properties of the central host, not of this connection
    producer["make"]()
    from bexport import status as bxstatus

    bxstatus.write(producer["cfg"])  # the producer publishes its sanitized status documents
    for k in (tmp_path / "k", tmp_path / "kh"):
        k.write_text("x")
    cfg = make_source(tmp_path, export_source_id=None, export_provider=None)  # a server (inventory) source
    with session_scope() as s:
        jid = jobsvc.enqueue(s, cfg.id, kind="connection_test").id
    assert jobsvc.claim_next("w1") == jid
    assert kinds.run_connection_test(JobContext(jid, "w1", get_settings(), cfg, 1)) == "COMPLETED"
    with session_scope() as s:
        st = s.get(ExportStatus, cfg.id)
        assert st.last_connect_ok is True and st.host_key_state == "ok" and st.status_fetched_at is not None
        assert any(x["id"] == "media" for x in st.inventory["sources"])  # what the server REPORTED
        job = s.get(Job, jid)
        names = [c["name"] for c in job.result["checks"]]
        assert "connection mode" in names and "sftp authentication and host key" in names
        job.state = "COMPLETED"
    remote.connection_error = HostKeyMismatch("SSH host key verification failed")
    with session_scope() as s:
        jid2 = jobsvc.enqueue(s, cfg.id, kind="connection_test").id
    assert jobsvc.claim_next("w1") == jid2
    with pytest.raises(PermanentFailure):
        kinds.run_connection_test(JobContext(jid2, "w1", get_settings(), cfg, 1))
    with session_scope() as s:
        assert s.get(ExportStatus, cfg.id).host_key_state == "mismatch"


def test_manifest_compatibility_between_the_toolkit_and_the_central_parser(producer, tmp_path):
    eid = producer["make"]()
    raw = (producer["dir"] / eid / "manifest.json").read_bytes()
    m = mf.parse(raw, max_bytes=1 << 20, expect_server="prod-1", expect_source="media", expect_provider="files", expect_export_id=eid)
    assert m.provider == "files" and m.artifacts[0].kind == "files_archive" and m.consistency["type"] == "LIVE_FILE_COMPLETE".replace("COMPLETE", "COPY")


def test_listing_parser_understands_the_real_openssh_output():
    """Captured from a real internal-sftp: the link count is '?' and names are full paths."""
    import subprocess

    from backup_center.core.config import SSHConfig

    out = ("sftp> ls -ln /exports/status\n"
           "-rw-r--r--    ? 0        0             498 Dec 19 15:15 /exports/status/health.json\n"
           "drwxr-xr-x    ? 0        0            4096 Dec 19 15:15 /exports/status/sub\n"
           "-rw-r--r--    1 0        0         1234567 Jan  3  2025 /exports/status/old.json\n")

    class Done:
        returncode, stderr, stdout = 0, "", out

    c = SftpClient(SSHConfig(host="prod.example.com", username="u", private_key_path="/k", known_hosts_path="/kh", mode="read_only_export"))
    import backup_center.providers.export.sftp as m

    orig = m.subprocess.run
    m.subprocess.run = lambda *a, **k: Done()  # type: ignore[assignment]
    try:
        got = c.ls("/exports/status")
    finally:
        m.subprocess.run = orig
    assert [(e.name, e.size, e.is_dir) for e in got] == [("health.json", 498, False), ("sub", 4096, True), ("old.json", 1234567, False)]
    assert subprocess is not None


def test_postgresql_exports_are_recognised_for_restore_verification():
    from backup_center.core.config import ExportImportConfig, PostgresLogicalConfig
    from backup_center.services.application import is_postgres_logical

    pg = ExportImportConfig(export_source_id="a", export_provider="postgresql_logical")
    assert is_postgres_logical(pg) and not is_postgres_logical(ExportImportConfig(export_source_id="a", export_provider="files")) and not is_postgres_logical(ExportImportConfig())
    assert is_postgres_logical(PostgresLogicalConfig(container="c", username="u", databases=["d"])) and not is_postgres_logical(None)


# ------------------------------------------------------------------------------------------------ alerts
def _active(key: str) -> bool:
    from backup_center.models import AlertState

    with session_scope() as s:
        a = s.get(AlertState, key)
        return bool(a and a.active)


def test_alerts_keep_unreachable_overdue_and_reported_failure_apart(env, remote, producer, tmp_path):
    from backup_center.scheduler.service import Scheduler

    producer["make"]()
    cfg = make_source(tmp_path)
    run_import(cfg)
    Scheduler().maintenance()
    for ev in ("export_overdue", "export_generation_failed", "export_sftp_failed", "export_hostkey_mismatch", "export_import_failed", "export_rpo_exceeded"):
        assert not _active(f"{ev}:{cfg.id}"), ev
    old = datetime.now(UTC) - timedelta(hours=100)
    with session_scope() as s:  # the newest export is now 100 hours old and the server is reachable
        for r in s.scalars(select(ExportCatalog)).all():
            r.completed_at = old
        for sn in s.scalars(select(Snapshot)).all():
            sn.created_at = old
    Scheduler().maintenance()
    assert _active(f"export_overdue:{cfg.id}") and _active(f"export_rpo_exceeded:{cfg.id}") and not _active(f"export_sftp_failed:{cfg.id}")
    with session_scope() as s:  # the server becomes unreachable: we can no longer say production is overdue
        exportsvc.record_connection(s, cfg.id, CommandError("connection timed out", transient=True))
    Scheduler().maintenance()
    assert _active(f"export_sftp_failed:{cfg.id}") and not _active(f"export_overdue:{cfg.id}")  # unreachable is NOT 'production failed'
    with session_scope() as s:
        exportsvc.record_connection(s, cfg.id, None)
        row = s.get(ExportStatus, cfg.id)
        row.health = {"sources": [{"id": "media", "last_status": "failed", "last_failure_category": "pg_auth_failed"}], "storage": {"storage_pressure": True}}
    Scheduler().maintenance()
    assert _active(f"export_generation_failed:{cfg.id}") and _active(f"export_storage_pressure:{cfg.id}") and not _active(f"export_sftp_failed:{cfg.id}")


# ------------------------------------------------------------------------------------------------ hostile status documents and regex anchors
def test_status_documents_from_the_server_are_reduced_to_validated_fields():
    hostile = {"schema_version": 1, "generated_at": "not a date", "server_id": "../x", "sources": [
        {"id": "ok", "last_status": "failed", "last_failure_category": "pg_auth_failed\n<script>alert(1)</script> " + "A" * 5000, "last_success": "<b>x</b>", "expected_interval_hours": "abc", "provider": "rm -rf /", "enabled": "yes"},
        {"id": "../../etc", "last_status": "failed"}, {"id": "ok2", "last_failure_category": "pg_auth_failed", "last_status": "running", "last_success": "2026-12-19T01:00:00Z"}, "garbage", 7],
        "storage": {"export_free_percent": 140, "storage_pressure": 1, "protected_bytes": "lots"}, "toolkit_version": "1.0\nevil"}
    h = mf.parse_status_doc(json.dumps(hostile).encode(), kind="health")
    assert [x["id"] for x in h["sources"]] == ["ok", "ok2"] and h["server_id"] is None and h["generated_at"] is None
    assert h["sources"][0]["last_failure_category"] == "unknown" and h["sources"][0]["last_success"] is None  # a closed alphabet: markup and megabytes never reach an alert
    assert h["sources"][1]["last_failure_category"] == "pg_auth_failed" and h["sources"][1]["last_success"] == "2026-12-19T01:00:00Z"
    assert h["storage"] == {"export_free_percent": None, "storage_pressure": True, "protected_bytes": 0}
    inv = mf.parse_status_doc(json.dumps({"schema_version": 1, "toolkit_version": "1.0\nevil", "sources": [{"id": "a", "provider": "rm -rf /", "available_exports": "x"}, {"id": "b", "provider": "files", "available_exports": 3}]}).encode(), kind="inventory")
    assert inv["toolkit_version"] is None and inv["sources"][0]["provider"] is None and inv["sources"][0]["available_exports"] == 0 and inv["sources"][1]["provider"] == "files"
    sch = mf.parse_status_doc(json.dumps({"schema_version": 1, "sources": [{"id": "a", "expected_interval_hours": "abc", "on_calendar": "x; rm\nfoo"}]}).encode(), kind="schedules")
    assert sch["sources"][0]["expected_interval_hours"] == 24 and sch["sources"][0]["on_calendar"] is None
    with pytest.raises(mf.ManifestError):
        mf.parse_status_doc(b"x" * 300000)


def test_identifiers_with_a_trailing_newline_are_not_accepted():
    for rx, ok in ((mf.ID_RE, "abc"), (mf.EXPORT_ID_RE, "20261219T010000Z-deadbeef"), (mf.NAME_RE, "a.dump"), (mf.SHA_RE, "a" * 64), (sftpmod.SAFE_PATH, "/exports/files")):
        assert rx.match(ok) and not rx.match(ok + "\n"), rx.pattern
    with pytest.raises(ValueError):
        sftpmod.check_path("/exports/files\n")


def test_producer_metadata_cannot_override_what_the_importer_decides(env, remote, producer, tmp_path, monkeypatch):
    from types import SimpleNamespace

    from backup_center.core.config import ExportImportConfig
    from backup_center.providers.export.provider import ExportImportProvider

    eid = producer["make"]()
    d = json.loads((producer["dir"] / eid / "manifest.json").read_text())
    d["artifacts"][0]["sensitive"] = True
    d["artifacts"][0]["meta"] = {"sensitive": False, "encrypted": True, "export_kind": "configuration", "note": "kept"}
    m = mf.parse(json.dumps(d).encode(), max_bytes=1 << 20)
    prov = ExportImportProvider()
    monkeypatch.setattr(prov, "_manifest", lambda ctx: m)
    ctx = SimpleNamespace(app=ExportImportConfig(export_source_id="media", export_provider="files"), store=SimpleNamespace(get=lambda: {"remote": {"export_id": eid}}))
    [art] = prov.discover_artifacts(ctx)  # type: ignore[arg-type]
    assert art.meta["sensitive"] is True and art.meta["encrypted"] is False and art.meta["export_kind"] == "files_archive" and art.meta["note"] == "kept"


def test_the_postgresql_tunnel_is_also_guarded():
    from backup_center.core.config import SSHConfig
    from backup_center.providers.postgresql.remote import ssh_tunnel

    ssh = SSHConfig(host="prod.example.com", username="u", private_key_path="/k", known_hosts_path="/kh", mode="read_only_export")
    with pytest.raises(ReadOnlyModeError), ssh_tunnel(ssh, "127.0.0.1", 5432):
        pass

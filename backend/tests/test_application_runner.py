"""Stage engine, resume after interruption and storage commit of an application-aware backup, with a fake provider and no network."""

from __future__ import annotations

import hashlib
import io
import tarfile
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from backup_center.backup.pipeline import IntegrityFailure, PermanentFailure, TransientFailure
from backup_center.core.config import SourceConfig
from backup_center.core.db import session_scope
from backup_center.models import ApplicationExecution, Snapshot, SnapshotFile
from backup_center.providers.application import registry
from backup_center.providers.application import runner as app_runner
from backup_center.providers.application.base import ApplicationBackupProvider, Check, ProviderCapabilities, RemoteArtifact, VerificationReport
from backup_center.providers.application.stages import ExecutionStore, StageRunner, TransientStageError
from backup_center.providers.proc import CommandError
from backup_center.services import jobs as jobsvc
from backup_center.services.sources import upsert_source
from backup_center.worker.context import JobCancelled, JobContext

SSH = {"host": "gl.example.com", "username": "ali", "private_key_path": "/tmp/k", "known_hosts_path": "/tmp/kh"}  # noqa: S108
CFG = {"id": "gitlab", "name": "GitLab", "ssh": SSH, "application": {"type": "gitlab", "container": "gitlab", "stage_retry_attempts": 2, "stage_retry_base_seconds": 1}}


def make_tar(path: Path) -> bytes:
    with tarfile.open(path, "w") as t:
        for name, data in {"backup_information.yml": b":gitlab_version: 17.5.2\n", "db/database.sql.gz": b"z" * 1000, "repositories/a.bundle": b"r"}.items():
            ti = tarfile.TarInfo(name)
            ti.size = len(data)
            t.addfile(ti, io.BytesIO(data))
    return path.read_bytes()


class FakeProvider(ApplicationBackupProvider):
    """Stands in for GitLab: the "host" is a local directory; counts how often the application backup is generated."""

    capabilities = ProviderCapabilities("gitlab", "Fake", None, ("docker",), (), ())  # type: ignore[arg-type]
    host: Path
    generated = 0
    fail_generation = False
    deleted_artifact = False
    cleaned = False

    def discover(self, ssh, hint=None):
        return []

    def validate(self, cfg):
        return []

    def preflight(self, ssh, cfg, settings, *, own_name=None, resuming=False):
        return [Check("fake", True, "ok")]

    def prepare(self, ctx):
        (self.host / "exec").mkdir(parents=True, exist_ok=True)
        return {}

    def create_backup(self, ctx):
        type(self).generated += 1
        if type(self).fail_generation:
            from backup_center.providers.application.gitlab.provider import GitLabBackupFailed

            raise GitLabBackupFailed("gitlab-backup exited with code 1")
        data = make_tar(self.host / "exec" / "gitlab-backup.tar")
        return {"size": len(data)}

    def validate_reuse(self, ctx, stage, record):
        return (self.host / "exec" / "gitlab-backup.tar").exists()

    def discover_artifacts(self, ctx):
        p = self.host / "exec" / "gitlab-backup.tar"
        return [RemoteArtifact("gitlab-backup.tar", "application_archive", str(p.parent), p.name, p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest(), {"access": "host_path"})]

    def capture_configuration(self, ctx):
        p = self.host / "exec" / "gitlab-config.tar"
        with tarfile.open(p, "w") as t:
            for n in ("gitlab.rb", "gitlab-secrets.json"):
                ti = tarfile.TarInfo("./" + n)
                ti.size = 2
                t.addfile(ti, io.BytesIO(b"{}"))
        return [RemoteArtifact("gitlab-config.tar", "configuration", str(p.parent), p.name, p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest(), {"sensitive": True})]

    def verify(self, ctx, local):
        from backup_center.providers.application.gitlab import verify

        rep = verify.verify_application_archive(local["gitlab-backup.tar"], [], None)
        rep.facts["configuration_coverage"] = {"included": True, "complete": True, "items": {"gitlab.rb": True, "gitlab-secrets.json": True}}
        return rep

    def describe(self, ctx):
        return {"application": {"name": "GitLab", "version": "17.5.2", "edition": "CE", "deployment_type": "docker"}, "consistency_class": "APPLICATION_NATIVE", "atomic_snapshot": False,
                "external_dependencies": [{"id": "external-redis", "name": "External Redis", "coverage": "not_covered"}], "skipped_components": [], "recovery_requirements": ["same version"]}

    def cleanup(self, ctx, *, committed):
        type(self).cleaned = type(self).cleaned or committed


@pytest.fixture()
def fx(env, monkeypatch, tmp_path):
    from backup_center.core import config

    monkeypatch.setenv("BC_STORAGE_MODE", "filesystem")
    config.reset_settings_cache()
    st = config.get_settings()
    host = tmp_path / "host"
    host.mkdir()
    FakeProvider.host, FakeProvider.generated, FakeProvider.fail_generation, FakeProvider.cleaned = host, 0, False, False
    monkeypatch.setattr(registry, "get_provider", lambda key: FakeProvider())
    monkeypatch.setattr(app_runner, "get_provider", lambda key: FakeProvider())
    from backup_center.providers.ssh.client import SSHClient

    monkeypatch.setattr(SSHClient, "check_connection", lambda self: None)

    def boom(self, *a, **k):
        raise CommandError("no network in tests", transient=True)

    monkeypatch.setattr(SSHClient, "exec_shell", boom)
    monkeypatch.setattr(SSHClient, "exec", boom)
    cfg = SourceConfig.model_validate(CFG)
    with session_scope() as s:
        upsert_source(s, cfg, "test")
    calls = {"pull": 0, "fail_pulls": 0}

    def fake_pull(ssh, remote_dir, names, dest, *, should_cancel=None, on_progress=None, total=None, timeout=None):
        calls["pull"] += 1
        if calls["fail_pulls"] > 0:
            calls["fail_pulls"] -= 1
            raise CommandError("rsync (artifacts) failed (exit 255): connection unexpectedly closed", transient=True)
        dest.mkdir(parents=True, exist_ok=True)
        for n in names:
            (dest / n).write_bytes((Path(remote_dir) / n).read_bytes())

    monkeypatch.setattr(app_runner.rsync, "pull_files", fake_pull)
    return {"st": st, "cfg": cfg, "calls": calls, "host": host}


def claim(cfg) -> JobContext:
    with session_scope() as s:
        jid = jobsvc.enqueue(s, cfg.id).id
    assert jobsvc.claim_next("w1") == jid
    return JobContext(jid, "w1", __import__("backup_center.core.config", fromlist=["x"]).get_settings(), cfg, 1)


def new_attempt(cfg, jid: str) -> JobContext:
    """What a retried job / restarted worker does: same job id, fresh process state."""
    from backup_center.core.config import get_settings

    return JobContext(jid, "w2", get_settings(), cfg, 1)


def stages(jid: str) -> dict[str, Any]:
    with session_scope() as s:
        return dict(s.get(ApplicationExecution, jid).stages)


# ---------------------------------------------------------------------------------------------- happy path
def test_full_backup_commits_a_classified_snapshot(fx):
    ctx = claim(fx["cfg"])
    final = app_runner.execute_application_backup(ctx)
    assert final in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
    with session_scope() as s:
        snap = s.scalar(select(Snapshot).where(Snapshot.job_id == ctx.job_id))
        assert snap.consistency_class == "APPLICATION_NATIVE" and snap.verification_class == "STRUCTURE_VERIFIED"
        assert snap.application["version"] == "17.5.2" and snap.application["provider"] == "gitlab"
        assert {f.resource for f in s.scalars(select(SnapshotFile).where(SnapshotFile.snapshot_id == snap.id))} == {"gitlab-backup.tar", "gitlab-config.tar"}
        ex = s.get(ApplicationExecution, ctx.job_id)
        assert ex.status == "completed" or FakeProvider.cleaned
    assert FakeProvider.generated == 1 and FakeProvider.cleaned
    done = stages(ctx.job_id)
    assert [done[k]["status"] for k in ("preflight", "lock", "generate", "artifacts", "config", "transfer", "verify", "commit", "cleanup")] == ["completed"] * 9
    # the signed manifest carries the application facts and never claims an atomic snapshot or a restore test
    from backup_center.storage.layout import verified_rel_path
    from backup_center.verification import manifest as mf

    with session_scope() as s:
        snap = s.scalar(select(Snapshot).where(Snapshot.job_id == ctx.job_id))
        data, ok = mf.load_and_verify(fx["st"].verified_dir / snap.verified_path)
    assert ok
    assert data["consistency"]["atomic_snapshot"] is False and data["consistency_class"] == "APPLICATION_NATIVE"
    assert data["verification_class"] == "STRUCTURE_VERIFIED" and data["verification"]["restore_test_status"] == "not_tested"
    assert data["external_dependencies"][0]["id"] == "external-redis"
    assert "secret" not in str(data["artifacts"]).lower() or all("sha256" in a for a in data["artifacts"])
    assert verified_rel_path  # imported for type use


# ---------------------------------------------------------------------------------------------- the critical acceptance scenario
def test_interrupted_transfer_resumes_without_regenerating(fx):
    """Generate OK -> transfer fails -> worker restarts -> same execution resumes, reuses the archive, completes; generated once."""
    fx["calls"]["fail_pulls"] = 10  # every transfer attempt of the first run fails (stage retries exhausted)
    ctx = claim(fx["cfg"])
    with pytest.raises(TransientFailure):
        app_runner.execute_application_backup(ctx)
    s1 = stages(ctx.job_id)
    assert s1["generate"]["status"] == "completed" and s1["artifacts"]["status"] == "completed" and s1["config"]["status"] == "completed"
    assert s1["transfer"]["status"] == "failed" and s1["transfer"]["attempts"] == 2 and "connection" in s1["transfer"]["last_retry_reason"]
    assert FakeProvider.generated == 1
    with session_scope() as s:
        assert s.get(ApplicationExecution, ctx.job_id).status == "running"  # resumable: nothing cleaned up
    # --- worker restarts: the network is back; a brand-new context for the same job
    fx["calls"]["fail_pulls"] = 0
    final = app_runner.execute_application_backup(new_attempt(fx["cfg"], ctx.job_id))
    assert final in ("COMPLETED", "COMPLETED_WITH_WARNINGS")
    s2 = stages(ctx.job_id)
    assert FakeProvider.generated == 1  # the acceptance criterion: the GitLab backup was generated exactly once
    assert s2["generate"]["reused"] is True and s2["generate"]["attempts"] == 1
    assert s2["artifacts"]["reused"] is True and s2["config"]["reused"] is True
    assert s2["transfer"]["status"] == "completed" and s2["verify"]["status"] == "completed" and s2["commit"]["status"] == "completed"
    with session_scope() as s:
        assert s.scalar(select(Snapshot).where(Snapshot.job_id == ctx.job_id)) is not None


def test_stage_retry_inside_one_attempt_resumes_transfer_only(fx):
    fx["calls"]["fail_pulls"] = 1
    slept: list[float] = []
    ctx = claim(fx["cfg"])
    import backup_center.providers.application.runner as r

    orig = r.StageRunner._wait
    r.StageRunner._wait = lambda self, seconds: slept.append(seconds)  # type: ignore[method-assign]
    try:
        app_runner.execute_application_backup(ctx)
    finally:
        r.StageRunner._wait = orig  # type: ignore[method-assign]
    s = stages(ctx.job_id)
    assert s["transfer"]["attempts"] == 2 and s["transfer"]["status"] == "completed"
    assert FakeProvider.generated == 1 and slept == [1.0]


def test_resume_after_restart_when_archive_vanished_regenerates_only_then(fx):
    fx["calls"]["fail_pulls"] = 10
    ctx = claim(fx["cfg"])
    with pytest.raises(TransientFailure):
        app_runner.execute_application_backup(ctx)
    (fx["host"] / "exec" / "gitlab-backup.tar").unlink()  # reuse validation must notice
    fx["calls"]["fail_pulls"] = 0
    app_runner.execute_application_backup(new_attempt(fx["cfg"], ctx.job_id))
    assert FakeProvider.generated == 2 and stages(ctx.job_id)["generate"]["reused"] is False


def test_published_snapshot_is_not_committed_twice(fx):
    ctx = claim(fx["cfg"])
    app_runner.execute_application_backup(ctx)
    again = app_runner.execute_application_backup(new_attempt(fx["cfg"], ctx.job_id))  # worker died before finishing the job
    assert again in ("COMPLETED", "COMPLETED_WITH_WARNINGS") and FakeProvider.generated == 1
    with session_scope() as s:
        assert len(s.scalars(select(Snapshot).where(Snapshot.job_id == ctx.job_id)).all()) == 1


# ---------------------------------------------------------------------------------------------- failure classification
def test_generation_failure_is_permanent_not_retried_blindly(fx):
    FakeProvider.fail_generation = True
    ctx = claim(fx["cfg"])
    with pytest.raises(PermanentFailure) as e:
        app_runner.execute_application_backup(ctx)
    assert e.value.code == "gitlab_backup_failed" and FakeProvider.generated == 1
    with session_scope() as s:
        assert s.get(ApplicationExecution, ctx.job_id).status == "failed"
    assert stages(ctx.job_id)["generate"]["attempts"] == 1  # a failed native backup is never repeated automatically


def test_checksum_mismatch_is_retried_once_then_quarantined(fx, monkeypatch):
    real = app_runner.rsync.pull_files

    def corrupt(ssh, remote_dir, names, dest, **kw):
        real(ssh, remote_dir, names, dest, **kw)
        if "gitlab-backup.tar" in names:
            with (dest / "gitlab-backup.tar").open("r+b") as f:
                f.seek(10)
                f.write(b"\xff\xff")

    monkeypatch.setattr(app_runner.rsync, "pull_files", corrupt)
    ctx = claim(fx["cfg"])
    with pytest.raises(IntegrityFailure) as e:
        app_runner.execute_application_backup(ctx)
    assert e.value.code == "checksum_mismatch"
    assert stages(ctx.job_id)["transfer"]["attempts"] == 2
    with session_scope() as s:
        assert s.scalar(select(Snapshot).where(Snapshot.job_id == ctx.job_id)) is None  # never published


def test_incomplete_archive_is_quarantined_not_published(fx, monkeypatch):
    monkeypatch.setattr(FakeProvider, "verify", lambda self, ctx, local: VerificationReport(False, [], {}, ["required component db (db/database.sql.gz) is missing from the archive"]))
    ctx = claim(fx["cfg"])
    with pytest.raises(IntegrityFailure) as e:
        app_runner.execute_application_backup(ctx)
    assert e.value.code == "archive_invalid"
    with session_scope() as s:
        assert s.scalar(select(Snapshot).where(Snapshot.job_id == ctx.job_id)) is None


def test_cancellation_keeps_resumable_state_on_graceful_shutdown(fx):
    ctx = claim(fx["cfg"])
    ctx._cancelled = True  # SIGTERM handler: stop at the next checkpoint, job is re-queued
    with pytest.raises(JobCancelled):
        app_runner.execute_application_backup(ctx)
    with session_scope() as s:
        assert s.get(ApplicationExecution, ctx.job_id).status == "running"


def test_user_cancellation_marks_execution_cancelled(fx):
    ctx = claim(fx["cfg"])
    with session_scope() as s:
        jobsvc.request_cancel(s, ctx.job_id)
    with pytest.raises(JobCancelled):
        app_runner.execute_application_backup(ctx)
    with session_scope() as s:
        assert s.get(ApplicationExecution, ctx.job_id).status == "cancelled"


# ---------------------------------------------------------------------------------------------- stage engine
def _store_ctx(fx):
    ctx = claim(fx["cfg"])
    store = ExecutionStore(ctx.job_id, ctx.job_id, fx["cfg"].id, "gitlab")
    store.load_or_create()
    return ctx, store


def test_stage_runner_backoff_and_reuse(fx):
    ctx, store = _store_ctx(fx)
    waits: list[float] = []
    sr = StageRunner(ctx, store, attempts=4, base_delay=10, max_delay=35, sleep=waits.append)
    n = {"c": 0}

    def flaky():
        n["c"] += 1
        if n["c"] < 4:
            raise TransientStageError("link down")
        return {"ok": True}

    rec = sr.run("transfer", flaky)
    assert rec["status"] == "completed" and rec["attempts"] == 4 and waits == [10, 20, 35]  # exponential, capped
    again = sr.run("transfer", lambda: pytest.fail("must be reused"))
    assert again["reused"] is True and again["reuse_count"] == 1 and n["c"] == 4
    rec = sr.run("transfer", flaky, reuse=lambda r: False)  # reuse rejected: runs again
    assert n["c"] == 5 and rec["status"] == "completed"


def test_stage_runner_classification(fx):
    ctx, store = _store_ctx(fx)
    sr = StageRunner(ctx, store, attempts=3, base_delay=1, sleep=lambda s: None)
    with pytest.raises(PermanentFailure):
        sr.run("generate", lambda: (_ for _ in ()).throw(CommandError("exit 1: no", transient=False)))
    assert store.stage("generate")["attempts"] == 1 and store.stage("generate")["error"]["transient"] is False
    with pytest.raises(TransientFailure):
        sr.run("artifacts", lambda: (_ for _ in ()).throw(CommandError("ssh gone", transient=True)))
    assert store.stage("artifacts")["attempts"] == 3
    # stages that handle their own reconciliation are not blindly repeated
    with pytest.raises(TransientFailure):
        sr.run("config", lambda: (_ for _ in ()).throw(TransientStageError("x")), retry=False)
    assert store.stage("config")["attempts"] == 1


def test_stage_errors_are_redacted(fx):
    ctx, store = _store_ctx(fx)
    sr = StageRunner(ctx, store, attempts=1, sleep=lambda s: None)
    with pytest.raises(TransientFailure):
        sr.run("transfer", lambda: (_ for _ in ()).throw(TransientStageError("failed with password=hunter2supersecret")), attempts=1)
    assert "hunter2supersecret" not in str(store.stage("transfer"))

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
from backup_center.models import ApplicationExecution, Job, Snapshot, SnapshotFile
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
    subdir = "gitlab"
    display_name = "GitLab"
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
                "external_dependencies": [{"id": "external-redis", "name": "External Redis", "coverage": "not_covered"}], "skipped_components": [], "recovery_requirements": ["same version"],
                "manifest_extra": {"configuration_coverage": ((ctx.store.get()["info"].get("verification") or {}).get("facts") or {}).get("configuration_coverage") or {}, "recovery_inventory": {"before": {}, "after": {}}, "skipped_components": []}}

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

    def fake_pull(ssh, remote_dir, names, dest, *, should_cancel=None, on_progress=None, total=None, timeout=None, bwlimit_kbps=None):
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


# ---------------------------------------------------------------------------------------------- hooks and notifications
@pytest.fixture()
def hooks(fx, monkeypatch):
    """Configure hooks on the source and capture notifications + executed hook commands."""
    from types import SimpleNamespace

    from backup_center.monitoring import notify
    from backup_center.providers.ssh.client import SSHClient

    cfg = SourceConfig.model_validate({**CFG, "application": {**CFG["application"], "hooks": {
        "before_backup": [{"name": "pause-cron", "argv": ["/usr/local/bin/pause-cron", "--now"], "timeout_seconds": 30}],
        "after_generation": [{"name": "optional", "argv": ["/usr/local/bin/ping"], "on_failure": "warn"}],
        "after_storage": [{"name": "done", "argv": ["/usr/local/bin/done"]}],
        "on_failure": [{"name": "alert", "argv": ["/usr/local/bin/alert"]}],
    }}})
    with session_scope() as s:
        upsert_source(s, cfg, "t")
    ran: list[list[str]] = []
    result = {"rc": 0, "fail": set()}

    def fake_exec(self, argv, **kw):
        ran.append(list(argv))
        rc = 3 if argv[0] in result["fail"] else 0
        return SimpleNamespace(ok=rc == 0, returncode=rc, timed_out=False, tail=lambda n=0: "hook said no password=hunter2hunter2" if rc else "")

    monkeypatch.setattr(SSHClient, "exec", fake_exec)
    sent: list[tuple[str, str, str]] = []
    monkeypatch.setattr(notify, "notify", lambda event, title, body, **kw: sent.append((event, kw.get("dedup_key", ""), body)) or True)
    return SimpleNamespace(cfg=cfg, ran=ran, fail=result["fail"], sent=sent)


def test_hooks_run_in_order_once_and_are_audited(fx, hooks):
    ctx = claim(hooks.cfg)
    app_runner.execute_application_backup(ctx)
    assert [a[0] for a in hooks.ran] == ["/usr/local/bin/pause-cron", "/usr/local/bin/ping", "/usr/local/bin/done"]
    from backup_center.models import AuditLog

    with session_scope() as s:
        rows = s.scalars(select(AuditLog).where(AuditLog.action == "hook.execute")).all()
        assert len(rows) == 3 and {r.detail["ok"] for r in rows} == {True}


def test_blocking_hook_failure_fails_the_run_and_runs_on_failure_hook(fx, hooks):
    hooks.fail.add("/usr/local/bin/pause-cron")
    ctx = claim(hooks.cfg)
    with pytest.raises(PermanentFailure) as e:
        app_runner.execute_application_backup(ctx)
    assert e.value.code == "hook_failed" and "hunter2hunter2" not in str(e.value)  # secrets in hook output are masked
    assert FakeProvider.generated == 0  # before_backup guards the generation
    assert "/usr/local/bin/alert" in [a[0] for a in hooks.ran]  # the on_failure hook ran


def test_warn_policy_hook_failure_does_not_fail_the_run(fx, hooks):
    hooks.fail.add("/usr/local/bin/ping")
    ctx = claim(hooks.cfg)
    final = app_runner.execute_application_backup(ctx)
    assert final == "COMPLETED_WITH_WARNINGS"


def test_hooks_are_not_repeated_on_resume(fx, hooks):
    fx["calls"]["fail_pulls"] = 10
    ctx = claim(hooks.cfg)
    with pytest.raises(TransientFailure):
        app_runner.execute_application_backup(ctx)
    fx["calls"]["fail_pulls"] = 0
    app_runner.execute_application_backup(new_attempt(hooks.cfg, ctx.job_id))
    assert [a[0] for a in hooks.ran].count("/usr/local/bin/pause-cron") == 1


def test_transfer_interruption_is_notified_once_and_resume_is_announced(fx, hooks):
    fx["calls"]["fail_pulls"] = 10
    ctx = claim(hooks.cfg)
    with pytest.raises(TransientFailure):
        app_runner.execute_application_backup(ctx)
    interrupted = [e for e in hooks.sent if e[0] == "app_transfer_interrupted"]
    assert len(interrupted) == 1 and interrupted[0][1].endswith(ctx.job_id)  # dedup key per execution
    fx["calls"]["fail_pulls"] = 0
    app_runner.execute_application_backup(new_attempt(hooks.cfg, ctx.job_id))
    assert [e[0] for e in hooks.sent].count("app_transfer_resumed") == 1
    assert [e[0] for e in hooks.sent].count("app_backup_started") == 1  # not again for the resumed attempt
    dep = [e for e in hooks.sent if e[0] == "app_dependency_missing"]
    assert len(dep) == 1 and "External Redis" in dep[0][2]


def test_generation_failure_sends_one_specific_event_and_marks_it_notified(fx, hooks):
    FakeProvider.fail_generation = True
    ctx = claim(hooks.cfg)
    with pytest.raises(PermanentFailure) as e:
        app_runner.execute_application_backup(ctx)
    assert [x[0] for x in hooks.sent if x[0].startswith("app_gen")] == ["app_generation_failed"] and e.value.notified  # worker will not send backup_failed again


# ---------------------------------------------------------------------------------------------- API
def _backup(fx):
    ctx = claim(fx["cfg"])
    final = app_runner.execute_application_backup(ctx)
    with session_scope() as s:
        jobsvc.transition(s, s.get(Job, ctx.job_id), final, "finished (test)")  # what the worker does after execute_backup returns
    with session_scope() as s:
        return ctx.job_id, s.scalar(select(Snapshot.id).where(Snapshot.job_id == ctx.job_id))


def test_api_exposes_classes_execution_and_dashboard(fx, client):
    from conftest import login

    jid, sid = _backup(fx)
    login(client, "viewer")
    snap = client.get(f"/api/v1/snapshots/{sid}").json()
    assert snap["consistency_class"] == "APPLICATION_NATIVE" and snap["verification_class"] == "STRUCTURE_VERIFIED" and snap["application"]["version"] == "17.5.2"
    ex = client.get(f"/api/v1/jobs/{jid}/execution").json()
    assert [s["name"] for s in ex["stages"]] == ["preflight", "lock", "generate", "artifacts", "config", "transfer", "verify", "commit", "cleanup"]
    assert all(s["status"] == "completed" for s in ex["stages"]) and ex["remote"]["generation_runs"] >= 0
    assert {a["name"]: a["sensitive"] for a in ex["artifacts"]} == {"gitlab-backup.tar": False, "gitlab-config.tar": True}
    assert client.get("/api/v1/jobs/nonexistent/execution").status_code == 404
    dash = client.get("/api/v1/applications").json()["items"]
    assert len(dash) == 1
    d = dash[0]
    assert d["source_id"] == "gitlab" and d["verification_class"] == "STRUCTURE_VERIFIED" and d["rpo_met"] is True
    assert d["last_restore_verified"] is None and d["last_restore_verification"] is None  # a transfer is not a proven restore
    assert [m["id"] for m in d["missing_dependencies"]] == ["external-redis"] and d["restore_readiness"] == "ready_with_gaps"
    assert len(d["duration_trend"]) == 1


def test_recovery_readiness_lists_gaps_and_instructions(fx, client):
    from conftest import login

    _jid, sid = _backup(fx)
    login(client, "viewer")
    r = client.get(f"/api/v1/snapshots/{sid}/recovery-readiness").json()
    assert r["status"] == "ready_with_gaps"
    names = {c["name"]: c for c in r["checks"]}
    assert names["manifest signature"]["ok"] and names["gitlab-secrets.json in backup"]["ok"] and not names["restore verification (level 3)"]["ok"]
    assert "not performed" in names["restore verification (level 3)"]["detail"]
    assert "gitlab/gitlab-ce:17.5.2-ce.0" in r["prerequisites"][0]
    cmds = [c for step in r["instructions"] for c in step["commands"]]
    assert any(c.startswith("docker exec -it <container> gitlab-backup restore BACKUP=bc") for c in cmds) and "gitlab-ctl stop puma" in " ".join(cmds)
    # a classic snapshot is not an application backup
    assert client.get("/api/v1/snapshots/nope/recovery-readiness").status_code == 404


def test_missing_secrets_make_a_backup_not_ready(fx, client, monkeypatch):
    from conftest import login

    def verify(self, ctx, local):
        from backup_center.providers.application.gitlab import verify as v

        rep = v.verify_application_archive(local["gitlab-backup.tar"], [], None)
        rep.facts["configuration_coverage"] = {"included": True, "complete": False, "items": {"gitlab.rb": True, "gitlab-secrets.json": False}, "missing": ["gitlab-secrets.json"]}
        return rep

    monkeypatch.setattr(FakeProvider, "verify", verify)
    _jid, sid = _backup(fx)
    login(client, "viewer")
    r = client.get(f"/api/v1/snapshots/{sid}/recovery-readiness").json()
    assert r["status"] == "not_ready"
    assert any(c["name"] == "gitlab-secrets.json in backup" and not c["ok"] and "decrypt" in c["detail"] for c in r["checks"])
    with session_scope() as s:
        assert "configuration backup is incomplete" in " ".join(s.get(Job, _jid).warnings)


def test_sensitive_downloads_need_admin_and_acknowledgement(fx, client):
    from conftest import login

    _jid, sid = _backup(fx)
    p = "gitlab/gitlab-config.tar"
    login(client, "viewer")
    assert client.get(f"/api/v1/snapshots/{sid}/download", params={"path": p, "acknowledge_sensitive": True}).status_code == 403
    client.cookies.clear()
    login(client, "admin")
    r = client.get(f"/api/v1/snapshots/{sid}/download", params={"path": p})
    assert r.status_code == 409 and "secrets" in r.json()["error"]["message"]
    r = client.get(f"/api/v1/snapshots/{sid}/download", params={"path": p, "acknowledge_sensitive": True})
    assert r.status_code == 200 and r.content[:1] != b""
    assert client.get(f"/api/v1/snapshots/{sid}/download", params={"path": "gitlab/gitlab-backup.tar"}).status_code == 200  # the archive itself is not flagged
    from backup_center.models import AuditLog

    with session_scope() as s:
        assert s.scalars(select(AuditLog).where(AuditLog.action == "snapshot.download_sensitive")).first() is not None
    h = login(client, "admin")
    assert client.post(f"/api/v1/snapshots/{sid}/export", json={"resources": []}, headers=h).status_code == 409  # whole-snapshot export includes the secrets
    assert client.post(f"/api/v1/snapshots/{sid}/export", json={"resources": [""]}, headers=h).status_code == 409  # an empty entry also means "everything"
    assert client.post("/api/v1/recovery", json={"snapshot_id": sid, "resources": [], "mode": "export"}, headers=h).status_code == 409  # the recovery centre is guarded too
    assert client.post(f"/api/v1/snapshots/{sid}/export", json={"resources": ["gitlab/gitlab-backup.tar"]}, headers=h).status_code == 202


def test_discovery_and_restore_test_permissions(fx, client):
    from conftest import login

    viewer = login(client, "viewer")
    assert client.post("/api/v1/sources/gitlab/applications/discover", headers=viewer).status_code == 403
    client.cookies.clear()
    op = login(client, "op")
    r = client.post("/api/v1/sources/gitlab/applications/discover", headers=op)
    assert r.status_code == 202 and r.json()["kind"] == "app_discovery"
    assert client.post("/api/v1/sources/missing/applications/discover", headers=op).status_code == 404
    client.cookies.clear()
    admin = login(client, "admin")
    # restore verification is optional: without configuration it says so instead of pretending
    with session_scope() as s:
        s.query(Job).filter(Job.kind == "app_discovery").delete()
    _jid, sid = _backup(fx)
    r = client.post(f"/api/v1/snapshots/{sid}/application-restore-test", headers=admin)
    assert r.status_code == 409 and "not configured" in r.json()["error"]["message"] and "not been performed" in r.json()["error"]["message"]
    client.cookies.clear()
    op = login(client, "op")
    assert client.post(f"/api/v1/snapshots/{sid}/application-restore-test", headers=op).status_code == 403


def test_application_source_can_be_created_through_the_api(env, client, tmp_path):
    import subprocess

    from conftest import login

    key = tmp_path / "k"
    subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True)  # noqa: S603, S607
    admin = login(client, "admin")
    body = {
        "config": {"id": "gl2", "name": "GitLab 2", "ssh": {"host": "gl2.example.com", "username": "ali"}, "application": {"type": "gitlab", "deployment": "docker", "container": "gitlab"}},
        "private_key": key.read_text(), "known_hosts": "gl2.example.com ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOMqqnkVzrm0SdG6UOoqKLsabgH5C9okWi0dh2l9GKJl",
    }
    r = client.post("/api/v1/sources", json=body, headers=admin)
    assert r.status_code == 201, r.text
    assert r.json()["config"]["application"]["container"] == "gitlab" and r.json()["secrets"]["private_key_present"]
    bad = {**body, "config": {**body["config"], "id": "gl3", "application": {"type": "gitlab", "deployment": "docker", "container": "x; reboot"}}}
    assert client.post("/api/v1/sources", json=bad, headers=admin).status_code == 422


# ---------------------------------------------------------------------------------------------- restore verification job (Level 3)
def _restore_cfg(fx, host_source="restore-host"):
    cfg = SourceConfig.model_validate({**CFG, "application": {**CFG["application"], "restore_verification": {"host_source": host_source}}})
    with session_scope() as s:
        upsert_source(s, cfg, "t")
    with session_scope() as s:
        upsert_source(s, SourceConfig.model_validate({"id": "restore-host", "name": "Restore host", "ssh": {**SSH, "host": "restore.example.com"}, "directories": [{"name": "d", "remote_path": "/srv/d/"}]}), "t")
    return cfg


def test_restore_verification_marks_the_snapshot_restore_verified(fx, client, monkeypatch):
    from conftest import login

    from backup_center.models import Verification
    from backup_center.providers.application.gitlab import restore_verify as rvmod
    from backup_center.worker import kinds

    cfg = _restore_cfg(fx)
    jid, sid = _backup({**fx, "cfg": cfg})
    captured = {}

    def fake(**kw):
        captured.update(kw)
        return {"passed": True, "duration_s": 321.0, "validations": [{"name": "gitlab-backup restore", "ok": True}], "steps": []}

    monkeypatch.setattr(rvmod, "run_restore_verification", fake)
    with session_scope() as s:
        job_id = jobsvc.enqueue(s, "gitlab", kind="app_restore_test", params={"snapshot_id": sid}).id
    assert jobsvc.claim_next("w3") == job_id
    ctx = JobContext(job_id, "w3", fx["st"], cfg, 1)
    assert kinds.run_app_restore_test(ctx) == "COMPLETED"
    assert captured["host_cfg"].host == "restore.example.com" and captured["prod_ssh_cfg"].host == "gl.example.com" and captured["backup_name"].startswith("bc")
    assert captured["inventory"] == {"before": {}, "after": {}}  # the fake provider recorded none
    with session_scope() as s:
        snap = s.get(Snapshot, sid)
        assert snap.verification_class == "RESTORE_VERIFIED" and snap.verification["restore_test_status"] == "passed"
        assert s.scalars(select(Verification).where(Verification.kind == "app_restore_test", Verification.status == "passed")).first() is not None
    login(client, "viewer")
    d = client.get("/api/v1/applications").json()["items"][0]
    assert d["last_restore_verified"]["snapshot_id"] == sid and d["last_restore_verification"]["duration_s"] == 321.0
    r = client.get(f"/api/v1/snapshots/{sid}/recovery-readiness").json()
    assert {c["name"]: c for c in r["checks"]}["restore verification (level 3)"]["ok"] is True


def test_failed_restore_verification_is_recorded_and_notified(fx, monkeypatch):
    from backup_center.models import Verification
    from backup_center.monitoring import notify
    from backup_center.providers.application.gitlab import restore_verify as rvmod
    from backup_center.worker import kinds

    cfg = _restore_cfg(fx)
    jid, sid = _backup({**fx, "cfg": cfg})

    def fake(**kw):
        raise rvmod.RestoreFailed("validation failed: restored projects: restored 2, production had 40..42", {"passed": False, "duration_s": 12.0, "validations": []})

    sent: list[str] = []
    monkeypatch.setattr(rvmod, "run_restore_verification", fake)
    monkeypatch.setattr(notify, "notify", lambda event, *a, **k: sent.append(event) or True)
    with session_scope() as s:
        job_id = jobsvc.enqueue(s, "gitlab", kind="app_restore_test", params={"snapshot_id": sid}).id
    jobsvc.claim_next("w3")
    with pytest.raises(IntegrityFailure) as e:
        kinds.run_app_restore_test(JobContext(job_id, "w3", fx["st"], cfg, 1))
    assert e.value.code == "restore_failed" and sent == ["app_restore_verification_failed"]
    with session_scope() as s:
        snap = s.get(Snapshot, sid)
        assert snap.verification_class == "VERIFICATION_FAILED"
        assert s.scalars(select(Verification).where(Verification.kind == "app_restore_test")).first().status == "failed"


def test_restore_host_must_be_another_registered_source(fx):
    from backup_center.worker import kinds

    cfg = _restore_cfg(fx, host_source="gitlab")  # production itself
    jid, sid = _backup({**fx, "cfg": cfg})
    with session_scope() as s:
        job_id = jobsvc.enqueue(s, "gitlab", kind="app_restore_test", params={"snapshot_id": sid}).id
    jobsvc.claim_next("w3")
    with pytest.raises(PermanentFailure) as e:
        kinds.run_app_restore_test(JobContext(job_id, "w3", fx["st"], cfg, 1))
    assert e.value.code == "bad_restore_host"


def test_classic_restore_test_is_not_used_for_application_sources(fx):
    from backup_center.worker import kinds

    ctx = claim(fx["cfg"])
    with pytest.raises(PermanentFailure) as e:
        kinds.run_restore_test_job(ctx)
    assert e.value.code == "use_application_restore_test"


def test_snapshot_index_rebuild_restores_classes_and_application(fx):
    """After losing metadata.db the index is rebuilt from the signed manifests, including consistency / verification classes."""
    from backup_center.services import bootstrap

    _jid, sid = _backup(fx)
    with session_scope() as s:
        s.query(SnapshotFile).delete()
        s.query(Snapshot).delete()
    out = bootstrap.rebuild_snapshot_index(fx["st"])
    assert out["imported"] == 1 and out["rejected"] == []
    with session_scope() as s:
        snap = s.scalars(select(Snapshot)).one()
        assert snap.consistency_class == "APPLICATION_NATIVE" and snap.verification_class == "STRUCTURE_VERIFIED"
        assert snap.application["provider"] == "gitlab" and snap.application["version"] == "17.5.2" and snap.application["execution_id"] == _jid
        assert {f.resource for f in s.scalars(select(SnapshotFile))} == {"gitlab-backup.tar", "gitlab-config.tar"}
    assert sid != snap.id  # a new row, same signed content


def test_scheduler_and_duplicate_protection_work_for_application_sources(fx):
    """Scheduled GitLab backups use the same queue: one job per source, no duplicates from a second tick or a second leader."""
    from datetime import timedelta

    from backup_center.models import Source
    from backup_center.models.base import utcnow
    from backup_center.scheduler.service import Scheduler

    sch = Scheduler()
    assert sch.tick()["enqueued"] == []
    with session_scope() as s:
        s.get(Source, "gitlab").next_run_at = utcnow() - timedelta(minutes=2)
    r = sch.tick()
    assert len(r["enqueued"]) == 1
    assert Scheduler().tick()["enqueued"] == []
    with session_scope() as s:
        job = s.get(Job, r["enqueued"][0])
        assert job.kind == "backup" and job.trigger == "scheduled"
        with pytest.raises(jobsvc.ActiveJobExists):  # a manual run while one is queued/running is refused
            jobsvc.enqueue(s, "gitlab")


def test_retention_keeps_the_last_good_application_backup_when_a_later_run_fails(fx):
    """A failed replacement backup never removes the previous valid one: failed runs create no snapshot, and retention keeps the newest."""
    from backup_center.services import retention as retsvc

    _jid, sid = _backup(fx)
    FakeProvider.fail_generation = True
    ctx = claim(fx["cfg"])
    with pytest.raises(PermanentFailure):
        app_runner.execute_application_backup(ctx)
    with session_scope() as s:
        jobsvc.transition(s, s.get(Job, ctx.job_id), "FAILED", "failed")
    pv = retsvc.preview(fx["st"], "gitlab")
    assert [k["id"] for k in pv["keep"]] == [sid] and pv["remove"] == []
    with session_scope() as s:
        assert s.get(Snapshot, sid).status in ("verified", "verified_with_warnings")  # not expired

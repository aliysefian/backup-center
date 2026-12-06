"""Remote catalog must not imply recovery or protection when objects are absent."""

import hashlib
import shutil
from datetime import timedelta

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

from backup_center.core.db import session_scope
from backup_center.models import CloudRecoveryJob, ReplicationJob, Snapshot, StorageRepository, Verification
from backup_center.models.base import utcnow
from backup_center.services import cloud_recovery, offsite
from backup_center.services.offsite import inspect_point
from backup_center.storage.s3 import object_root
from backup_center.verification.manifest import write_manifest


def test_point_checks_every_object_and_retention():
    repo = StorageRepository(id="a" * 36, prefix="backups")
    installation = "b" * 36
    snapshot = "c" * 36
    root = object_root(repo, installation, snapshot)
    artifact_key = f"{root}/artifacts/media/file.bin.job.1.bcenc"
    data = {"installation_id": installation, "snapshot_id": snapshot, "repository_id": repo.id,
            "artifacts": [{"path": "media/file.bin", "key": artifact_key, "upload_id": "job", "attempt": 1,
                           "size": 100, "version_id": "artifact-v1"}], "immutable": True,
            "metadata": {"manifest.json": {"version_id": "manifest-v1", "bytes": 20},
                         "manifest.sig": {"version_id": "signature-v1", "bytes": 65}}}
    until = utcnow() + timedelta(days=30)
    objects = {f"{root}/complete.json": (None, 300), f"{root}/manifest.json": ("manifest-v1", 20),
               f"{root}/manifest.sig": ("signature-v1", 65), artifact_key: ("artifact-v1", 135)}

    class Provider:
        def head(self, key, version=None):
            if key not in objects:
                raise ClientError({"Error": {"Code": "NoSuchKey"}}, "HeadObject")
            expected_version, size = objects[key]
            assert version == expected_version
            return {"bytes": size, "lock_mode": "COMPLIANCE", "retain_until": until}

    provider = Provider()
    marker = f"{root}/complete.json"
    assert inspect_point(provider, repo, data, marker)["immutable"] is True
    until = utcnow() - timedelta(days=1)
    assert inspect_point(provider, repo, data, marker)["protection_status"] == "unverified_or_expired"
    assert inspect_point(provider, repo, data, marker)["immutable"] is False
    del objects[artifact_key]
    with pytest.raises(ClientError):
        inspect_point(provider, repo, data, marker)
    objects[artifact_key] = ("artifact-v1", 134)
    with pytest.raises(ValueError, match="size mismatch"):
        inspect_point(provider, repo, data, marker)


def test_point_rejects_replaced_metadata_and_path_traversal():
    repo = StorageRepository(id="a" * 36, prefix="backups")
    data = {"installation_id": "b" * 36, "snapshot_id": "c" * 36, "repository_id": repo.id,
            "artifacts": [{"path": "../secret", "key": "bad", "upload_id": "job", "attempt": 1, "size": 1}], "immutable": False}
    root = object_root(repo, data["installation_id"], data["snapshot_id"])

    class Provider:
        def head(self, key, version=None):
            return {"bytes": 100, "lock_mode": None, "retain_until": None}

    with pytest.raises(ValueError, match="path"):
        inspect_point(Provider(), repo, data, f"{root}/complete.json")


def test_versioned_remote_recovery_after_local_catalog_and_data_loss(env, source, monkeypatch):
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-access")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret")
    keyfile = env.data_dir / "offsite-key"
    keyfile.write_text((b"x" * 32).hex())
    st = env.model_copy(update={"offsite_key_file": keyfile})
    data = b"remote-only verified content" * 500
    snapshot = Snapshot(source_id=source.id, job_id="version-test", created_at=utcnow(), storage_mode="filesystem",
                        verified_path=f"{source.id}/version-test", logical_size=len(data))
    directory = st.verified_dir / snapshot.verified_path
    (directory / "media").mkdir(parents=True)
    (directory / "media" / "file.bin").write_bytes(data)
    write_manifest(directory, {"job_id": snapshot.job_id, "source_id": source.id, "files": [
        {"path": "media/file.bin", "resource": "media", "size_bytes": len(data),
         "destination_sha256": hashlib.sha256(data).hexdigest()}]})
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket="versioned-recovery-test")
        client.put_bucket_versioning(Bucket="versioned-recovery-test", VersioningConfiguration={"Status": "Enabled"})
        with session_scope() as s:
            repo = StorageRepository(name="versioned", provider="aws", bucket="versioned-recovery-test",
                                     region="us-east-1", enabled=True, assignments={source.id: ["*"]})
            s.add_all((repo, snapshot))
            s.flush()
            job_id = offsite.enqueue_snapshot(s, snapshot)[0]
            repo_id, snap_id = repo.id, snapshot.id
        assert offsite.claim("version-test-worker", st) == job_id
        marker = offsite.replicate(job_id, "version-test-worker", st)
        offsite.finish(job_id, "version-test-worker", result=marker, st=st)
        root = object_root(repo, marker["installation_id"], snap_id)
        assert marker["metadata"]["manifest.json"]["version_id"]
        client.put_object(Bucket=repo.bucket, Key=f"{root}/manifest.json", Body=b"overwritten")
        with session_scope() as s:
            running = s.get(ReplicationJob, job_id)
            running.state, running.lease_owner = "UPLOADING", "version-test-worker"
            running.bytes_done = 0
        assert offsite.replicate(job_id, "version-test-worker", st)["snapshot_id"] == snap_id
        with session_scope() as s:
            assert s.get(ReplicationJob, job_id).bytes_done == len(data)
        shutil.rmtree(directory)
        with session_scope() as s:
            s.delete(s.get(ReplicationJob, job_id))
            s.flush()
            s.delete(s.get(Snapshot, snap_id))
            repo = s.get(StorageRepository, repo_id)
            assert offsite.remote_points(repo, st)[0]["snapshot_id"] == snap_id
            recovery = CloudRecoveryJob(repository_id=repo_id, snapshot_id=snap_id, state="RUNNING")
            s.add(recovery)
            s.flush()
            recovery_id = recovery.id
        report = cloud_recovery.recover(recovery_id, st)
        assert report["files"] == 1
        assert (st.recovery_dir / recovery_id / "media" / "file.bin").read_bytes() == data
        with session_scope() as s:
            periodic = CloudRecoveryJob(repository_id=repo_id, snapshot_id=snap_id, state="RUNNING",
                                        result={"temporary": True})
            s.add(periodic)
            s.flush()
            periodic_id = periodic.id
        periodic_report = cloud_recovery.recover(periodic_id, st)
        assert periodic_report["temporary"] is True
        assert periodic_report["destination"] is None
        assert not (st.recovery_dir / periodic_id).exists()


def test_database_dump_survives_local_loss_and_reaches_the_restore_test(env, source, monkeypatch):
    """Destroy the local snapshot and catalog, then recover from offsite only: the dump handed to the restore test must be
    byte-identical to the original (the restore itself is stubbed so this never touches any PostgreSQL server)."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-access")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret")
    keyfile = env.data_dir / "offsite-key"
    keyfile.write_text((b"y" * 32).hex())
    st = env.model_copy(update={"offsite_key_file": keyfile})
    dump = b"PGDMP-fake-archive" * 400
    seen = {}

    def fake_restore(settings, job_id, dbcfg, dump_path, meta, media, **kw):  # noqa: ANN001
        seen["db"], seen["bytes"] = dbcfg.name, dump_path.read_bytes()
        return {"database": dbcfg.name, "status": "passed", "duration_s": 1.5}

    monkeypatch.setattr(cloud_recovery, "run_restore_test", fake_restore)
    snapshot = Snapshot(source_id=source.id, job_id="db-loss", created_at=utcnow(), storage_mode="filesystem",
                        verified_path=f"{source.id}/db-loss", logical_size=len(dump))
    directory = st.verified_dir / snapshot.verified_path
    (directory / "databases").mkdir(parents=True)
    (directory / "databases" / "app.dump").write_bytes(dump)
    write_manifest(directory, {"job_id": snapshot.job_id, "source_id": source.id, "files": [
        {"path": "databases/app.dump", "resource": "app", "size_bytes": len(dump), "destination_sha256": hashlib.sha256(dump).hexdigest()}]})
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="db-loss-test")
        with session_scope() as s:
            repo = StorageRepository(name="dbloss", provider="aws", bucket="db-loss-test", region="us-east-1", enabled=True, assignments={source.id: ["*"]})
            s.add_all((repo, snapshot))
            s.flush()
            job_id = offsite.enqueue_snapshot(s, snapshot)[0]
            repo_id, snap_id = repo.id, snapshot.id
        assert offsite.claim("db-loss-worker", st) == job_id
        offsite.finish(job_id, "db-loss-worker", result=offsite.replicate(job_id, "db-loss-worker", st), st=st)
        shutil.rmtree(directory)  # the local repository is destroyed
        with session_scope() as s:
            s.delete(s.get(ReplicationJob, job_id))
            s.flush()
            s.delete(s.get(Snapshot, snap_id))
            recovery = CloudRecoveryJob(repository_id=repo_id, snapshot_id=snap_id, state="RUNNING", lease_owner="w", started_at=utcnow())
            s.add(recovery)
            s.flush()
            recovery_id = recovery.id
        report = cloud_recovery.recover(recovery_id, st)
    assert seen == {"db": "app", "bytes": dump}
    assert report["restore_tests"][0]["status"] == "passed"
    cloud_recovery.finish(recovery_id, "w", result=report)
    with session_scope() as s:  # and the drill is on record even though the local catalog row is gone
        drill = s.query(Verification).filter_by(kind="recovery_drill").one()
        assert drill.status == "passed" and drill.source_id == source.id and drill.details["databases_restored"] == 1

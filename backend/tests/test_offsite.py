"""Remote recovery checks use an in-memory object store; live providers are opt-in."""

import hashlib
import io
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.exceptions import InvalidTag

from backup_center.core.db import session_scope
from backup_center.models import ReplicationJob, Snapshot, StorageRepository
from backup_center.models.base import utcnow
from backup_center.services import cloud_recovery, offsite
from backup_center.storage.s3 import EncryptReader, decrypt_stream, object_root
from backup_center.verification.manifest import write_manifest


def test_streaming_encryption_roundtrip_and_tamper():
    key = b"z" * 32
    original = b"bytes\x00" * 200_000
    reader = EncryptReader(iter((original[:123], original[123:])), key, "artifact")
    encrypted = b"".join(iter(lambda: reader.read(701), b""))
    output = io.BytesIO()
    plain, cipher, size = decrypt_stream(io.BytesIO(encrypted), key, "artifact", output.write)
    assert output.getvalue() == original
    assert (plain, cipher, size) == (hashlib.sha256(original).hexdigest(), hashlib.sha256(encrypted).hexdigest(), len(original))
    tampered = bytearray(encrypted)
    tampered[50] ^= 1
    with pytest.raises(InvalidTag):
        decrypt_stream(io.BytesIO(tampered), key, "artifact")
    with pytest.raises(InvalidTag):
        decrypt_stream(io.BytesIO(encrypted), key, "different artifact")
    with pytest.raises(InterruptedError):
        decrypt_stream(io.BytesIO(encrypted), key, "artifact", cancel=lambda: True)


def test_endpoint_and_key_validation(monkeypatch):
    from botocore.exceptions import ClientError

    from backup_center.storage.s3 import _status, endpoint_url

    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **k: [(None, None, None, None, ("169.254.169.254", 443))])
    with pytest.raises(ValueError, match="private"):
        endpoint_url("https://metadata.example", "metadata.example")
    with pytest.raises(ValueError):
        endpoint_url("http://storage.example", "storage.example")
    with pytest.raises(ValueError):
        endpoint_url("https://storage.example@metadata.example", "metadata.example")
    repo = StorageRepository(prefix="backup-center", name="test", provider="s3", bucket="bucket")
    with pytest.raises(ValueError):
        object_root(repo, "../escape", "snapshot")
    assert _status(ClientError({"Error": {"Code": "AccessDenied"}}, "GetBucketVersioning")) == "permission_denied"
    assert _status(ClientError({"Error": {"Code": "NotImplemented"}}, "GetObjectLockConfiguration")) == "unsupported"
    assert _status(ClientError({"Error": {"Code": "NoSuchLifecycleConfiguration"}}, "GetBucketLifecycleConfiguration")) == "requires_configuration"


def test_custom_s3_request_guard(env, monkeypatch):
    from types import SimpleNamespace

    from backup_center.storage.s3 import S3StorageProvider

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-access")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret")
    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **k: [(None, None, None, None, ("8.8.8.8", 443))])
    repo = StorageRepository(provider="s3", bucket="test-bucket", endpoint="https://storage.example", region="us-east-1")
    provider = S3StorageProvider(repo, env.model_copy(update={"s3_allowed_endpoints": "storage.example"}))
    provider._guard_request(SimpleNamespace(url="https://test-bucket.storage.example/path"))
    with pytest.raises(ValueError, match="escaped"):
        provider._guard_request(SimpleNamespace(url="https://metadata.internal/path"))
    monkeypatch.setattr("socket.getaddrinfo", lambda *a, **k: [(None, None, None, None, ("169.254.169.254", 443))])
    with pytest.raises(ValueError, match="private"):
        provider._guard_request(SimpleNamespace(url="https://storage.example/path"))


def test_repository_schedule_and_minimum_lock():
    from backup_center.services.offsite import _protected, next_replication_at

    repo = StorageRepository(replication_time_utc="03:30")
    now = datetime(2026, 12, 2, 4, 0, tzinfo=UTC)
    assert next_replication_at(repo, now) == datetime(2026, 12, 3, 3, 30, tzinfo=UTC)
    repo.replication_time_utc = None
    assert next_replication_at(repo, now) == now
    locked = {"lock_mode": "COMPLIANCE", "retain_until": datetime.now(UTC) + timedelta(days=2)}
    assert _protected(locked, 1)
    assert not _protected(locked, 3)


def test_interrupted_cloud_check_is_requeued(env):
    from backup_center.models import CloudRecoveryJob, StorageRepository

    with session_scope() as s:
        repo = StorageRepository(name="interrupt test", provider="aws", bucket="interrupt-bucket", region="us-east-1")
        s.add(repo)
        s.flush()
        check = CloudRecoveryJob(repository_id=repo.id, snapshot_id="old-snapshot", kind="VERIFY")
        s.add(check)
        s.flush()
        check_id = check.id
    assert cloud_recovery.claim("worker-one", env) == check_id
    cloud_recovery.finish(check_id, "worker-one", error=InterruptedError("shutdown"))
    assert cloud_recovery.claim("worker-two", env) == check_id


class MemoryS3:
    objects: dict[str, bytes] = {}

    def __init__(self, repo, settings):
        self.repo = repo

    def capabilities(self):
        return {"object_lock": "requires_configuration", "versioning": "requires_configuration"}

    def head(self, key, version=None):
        return {"bytes": len(self.objects[key]), "version_id": None, "lock_mode": None, "retain_until": None}

    def upload(self, key, reader):
        self.objects[key] = b"".join(iter(lambda: reader.read(8192), b""))
        return self.head(key)

    def put(self, key, payload):
        self.objects[key] = payload
        return self.head(key)

    def get(self, key, version=None):
        if key not in self.objects:
            from botocore.exceptions import ClientError

            raise ClientError({"Error": {"Code": "NoSuchKey"}}, "GetObject")
        return io.BytesIO(self.objects[key])

    def list(self, prefix):
        return ({"Key": k} for k in self.objects if k.startswith(prefix))


def test_replication_and_catalog_free_recovery(env, source, monkeypatch):
    from backup_center.core.config import get_settings

    keyfile = env.data_dir / "offsite-key"
    keyfile.write_text((b"x" * 32).hex())
    monkeypatch.setenv("BC_OFFSITE_KEY_FILE", str(keyfile))
    from backup_center.core import config

    config.reset_settings_cache()
    st = get_settings()
    MemoryS3.objects = {}
    monkeypatch.setattr(offsite, "S3StorageProvider", MemoryS3)
    monkeypatch.setattr(cloud_recovery, "S3StorageProvider", MemoryS3)
    media = b"representative media contents" * 100
    digest = hashlib.sha256(media).hexdigest()
    snap = Snapshot(source_id=source.id, job_id="job-001", created_at=utcnow(), storage_mode="filesystem",
                    verified_path=f"{source.id}/2026/12/02/test", logical_size=len(media))
    d = st.verified_dir / snap.verified_path
    (d / "media").mkdir(parents=True)
    (d / "media" / "image.bin").write_bytes(media)
    write_manifest(d, {"job_id": snap.job_id, "source_id": source.id, "files": [
        {"path": "media/image.bin", "resource": "media", "size_bytes": len(media), "destination_sha256": digest}]})
    with session_scope() as s:
        s.add(snap)
        repo = StorageRepository(name="Test cloud", provider="aws", bucket="offsite-bucket", region="us-east-1",
                                 enabled=True, assignments={source.id: ["*"]})
        s.add(repo)
        s.flush()
        ids = offsite.enqueue_snapshot(s, snap)
        assert len(ids) == 1 and not offsite.enqueue_snapshot(s, snap)
        job_id, repo_id, snap_id = ids[0], repo.id, snap.id
    with session_scope() as s:
        j = s.get(ReplicationJob, job_id)
        j.lease_owner = "tester"
        j.state = "UPLOADING"
    result = offsite.replicate(job_id, "tester", st)
    assert f".{job_id}.0.bcenc" in result["artifacts"][0]["key"]
    offsite.finish(job_id, "tester", result=result, st=st)
    with session_scope() as s:
        repository = s.get(StorageRepository, repo_id)
        assert len(offsite.remote_points(repository, st)) == 1
        assert s.get(ReplicationJob, job_id).state == "COMPLETED"
    # Local catalog and local snapshot data are absent. Discovery uses only S3.
    import shutil

    shutil.rmtree(d)
    with session_scope() as s:
        s.delete(s.get(ReplicationJob, job_id))
        s.flush()
        s.delete(s.get(Snapshot, snap_id))
    with session_scope() as s:
        repository = s.get(StorageRepository, repo_id)
        assert offsite.remote_points(repository, st)[0]["snapshot_id"] == snap_id
        from backup_center.models import CloudRecoveryJob

        recovery = CloudRecoveryJob(repository_id=repo_id, snapshot_id=snap_id, state="RUNNING")
        s.add(recovery)
        s.flush()
        recovery_id = recovery.id
    report = cloud_recovery.recover(recovery_id, st)
    assert report["files"] == 1
    assert (st.recovery_dir / recovery_id / "media" / "image.bin").read_bytes() == media
    with session_scope() as s:
        check = CloudRecoveryJob(repository_id=repo_id, snapshot_id=snap_id, state="RUNNING", kind="VERIFY")
        s.add(check)
        s.flush()
        check_id = check.id
    assert cloud_recovery.verify_remote(check_id, st)["verified_bytes"] == len(media)
    MemoryS3.objects[result["artifacts"][0]["key"]] = b"corrupt"
    with pytest.raises(ValueError):
        cloud_recovery.verify_remote(check_id, st)
    with session_scope() as s:
        recovery = CloudRecoveryJob(repository_id=repo_id, snapshot_id=snap_id, state="RUNNING")
        s.add(recovery)
        s.flush()
        corrupt_id = recovery.id
    with pytest.raises(ValueError):
        cloud_recovery.recover(corrupt_id, st)


def test_sdk_multipart_upload_and_streaming_readback(env, monkeypatch):
    import boto3
    from moto import mock_aws

    from backup_center.storage.s3 import S3StorageProvider

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-access")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    repo = StorageRepository(name="sdk test", provider="aws", bucket="moto-test-bucket", region="us-east-1",
                             storage_class="STANDARD_IA", server_side_encryption="AES256")
    contents = b"x" * (9 * 1024 * 1024)
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket=repo.bucket)
        storage = S3StorageProvider(repo, env)
        key = b"k" * 32
        reader = EncryptReader((contents[i:i + 1024 * 1024] for i in range(0, len(contents), 1024 * 1024)), key, "test/key")
        info = storage.upload("test/key", reader)
        assert info["bytes"] == len(contents) + 35
        head = storage.client.head_object(Bucket=repo.bucket, Key="test/key")
        assert head["StorageClass"] == "STANDARD_IA"
        assert head["ServerSideEncryption"] == "AES256"
        with storage.get("test/key") as stream:
            digest, _, count = decrypt_stream(stream, key, "test/key")
        assert digest == hashlib.sha256(contents).hexdigest()
        assert count == len(contents)
        assert storage.capabilities()["object_lock"] != "supported"


def test_sdk_end_to_end_replication_and_restore(env, source, monkeypatch):
    import boto3
    from moto import mock_aws

    from backup_center.core.config import get_settings, reset_settings_cache
    from backup_center.models import CloudRecoveryJob

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test-access")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test-secret")
    keyfile = env.data_dir / "offsite-key"
    keyfile.write_text((b"x" * 32).hex())
    monkeypatch.setenv("BC_OFFSITE_KEY_FILE", str(keyfile))
    reset_settings_cache()
    st = get_settings()
    media = b"cloud SDK recovery fixture" * 1000
    snap = Snapshot(source_id=source.id, job_id="moto-backup", created_at=utcnow(), storage_mode="filesystem",
                    verified_path=f"{source.id}/2026/12/02/moto", logical_size=len(media))
    directory = st.verified_dir / snap.verified_path
    (directory / "media").mkdir(parents=True)
    (directory / "media" / "item.bin").write_bytes(media)
    write_manifest(directory, {"job_id": snap.job_id, "source_id": source.id, "files": [
        {"path": "media/item.bin", "resource": "media", "size_bytes": len(media),
         "destination_sha256": hashlib.sha256(media).hexdigest()}]})
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="cloud-recovery-test")
        with session_scope() as s:
            repo = StorageRepository(name="moto recovery", provider="aws", bucket="cloud-recovery-test", region="us-east-1",
                                     enabled=True, assignments={source.id: ["*"]})
            s.add_all((repo, snap))
            s.flush()
            ids = offsite.enqueue_snapshot(s, snap)
            repo_id, snap_id = repo.id, snap.id
        assert offsite.claim("sdk-worker", st) == ids[0]
        marker = offsite.replicate(ids[0], "sdk-worker", st)
        offsite.finish(ids[0], "sdk-worker", result=marker, st=st)
        with session_scope() as s:
            assert offsite.remote_points(s.get(StorageRepository, repo_id), st)[0]["snapshot_id"] == snap_id
            job = CloudRecoveryJob(repository_id=repo_id, snapshot_id=snap_id)
            s.add(job)
            s.flush()
            recovery_id = job.id
        assert cloud_recovery.claim("sdk-worker", st) == recovery_id
        report = cloud_recovery.recover(recovery_id, st)
        assert report["files"] == 1
        assert (st.recovery_dir / recovery_id / "media" / "item.bin").read_bytes() == media


def test_repository_api_roles_and_redacted_credentials(client, source):
    from conftest import login

    payload = {"name": "Account A", "provider": "aws", "bucket": "private-backup-bucket", "region": "us-east-1",
               "access_key_id": "sensitive-access", "secret_access_key": "sensitive-secret", "assignments": {source.id: ["*"]}}
    viewer = login(client, "viewer")
    assert client.post("/api/v1/offsite/repositories", json=payload, headers=viewer).status_code == 403
    admin = login(client, "admin")
    response = client.post("/api/v1/offsite/repositories", json=payload, headers=admin)
    assert response.status_code == 201, response.text
    repo_id = response.json()["id"]
    assert response.json()["credentials_present"] is True
    listed = client.get("/api/v1/offsite/repositories").text
    assert "sensitive-access" not in listed and "sensitive-secret" not in listed
    assert client.post("/api/v1/offsite/repositories", json=payload, headers=admin).status_code == 409
    assert client.patch(f"/api/v1/offsite/repositories/{repo_id}", json={"enabled": True}, headers=admin).status_code == 200


def test_queue_claim_and_retention_guard(env, source):
    from backup_center.services.retention import _active_protect

    with session_scope() as s:
        repository = StorageRepository(name="future offsite", provider="aws", bucket="future-bucket", region="us-east-1",
                                       enabled=True, assignments={source.id: ["*"]})
        s.add(repository)
        s.flush()
        snapshot = Snapshot(source_id=source.id, job_id="job-after-repo", created_at=utcnow(), storage_mode="filesystem",
                            verified_path="future/test", logical_size=1)
        s.add(snapshot)
        s.flush()
        assert snapshot.id in _active_protect(s, source.id)  # publication-to-enqueue gap
        ids = offsite.enqueue_snapshot(s, snapshot)
        snapshot_id = snapshot.id
    assert offsite.claim("worker-one", env) == ids[0]
    assert offsite.claim("worker-two", env) is None
    with session_scope() as s:
        assert snapshot_id in _active_protect(s, source.id)


def test_additive_migration_preserves_historical_snapshots(tmp_path, monkeypatch):
    import sqlite3

    from alembic import command
    from alembic.config import Config

    from backup_center.core.config import reset_settings_cache
    from backup_center.services.bootstrap import migrations_dir

    monkeypatch.setenv("BC_DATA_DIR", str(tmp_path))
    reset_settings_cache()
    path = tmp_path / "metadata.db"
    cfg = Config()
    cfg.set_main_option("script_location", str(migrations_dir()))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{path}")
    command.upgrade(cfg, "0002")
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO snapshots (id,source_id,job_id,created_at,storage_mode,verified_path,logical_size,file_count,pinned,status,consistency_mode,verification,config_revision) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   ("historical-id", "old-source", "historical-job", "2026-01-01", "filesystem", "old/path", 47, 1, 0, "verified", "best_effort", "{}", 1))
    command.upgrade(cfg, "head")
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT id,logical_size FROM snapshots WHERE id='historical-id'").fetchone() == ("historical-id", 47)
        assert db.execute("SELECT version_num FROM alembic_version").fetchone() == ("0007",)
    reset_settings_cache()


def test_periodic_remote_checks_are_durable_and_not_duplicated(env, source):
    from sqlalchemy import select

    from backup_center.models import CloudRecoveryJob
    from backup_center.scheduler.service import Scheduler

    with session_scope() as s:
        repo = StorageRepository(name="periodic", provider="aws", bucket="periodic-bucket", region="us-east-1",
                                 enabled=True, assignments={source.id: ["*"]})
        snap = Snapshot(source_id=source.id, job_id="old-complete", created_at=utcnow() - timedelta(days=40),
                        storage_mode="filesystem", verified_path="old", logical_size=1)
        s.add_all((repo, snap))
        s.flush()
        s.add(ReplicationJob(repository_id=repo.id, snapshot_id=snap.id, state="COMPLETED",
                             finished_at=utcnow() - timedelta(days=40)))
        repo_id = repo.id
    scheduler = Scheduler()
    scheduler.maintenance()
    scheduler.maintenance()
    with session_scope() as s:
        checks = s.scalars(select(CloudRecoveryJob).where(CloudRecoveryJob.repository_id == repo_id)).all()
        assert {j.kind for j in checks} == {"VERIFY", "RECOVER"}
        assert len(checks) == 2


def test_edit_connection_and_delete_repository(env):
    from fastapi import HTTPException

    from backup_center.api.routes.offsite import RepositoryPatch, delete_repository, edit_repository

    class P:
        name = "admin"

    class R:
        client = None
        headers: dict = {}

    with session_scope() as s:
        repo = StorageRepository(name="edit-me", provider="s3", bucket="old-bucket", endpoint="https://x.example", region="bad region", prefix="backup-center")
        s.add(repo)
        s.flush()
        rid = repo.id
        edit_repository(rid, RepositoryPatch(region="default", bucket="new-bucket"), R(), s, P())
        assert (repo.region, repo.bucket) == ("default", "new-bucket")
        s.add(ReplicationJob(repository_id=rid, snapshot_id="s", bytes_done=5))
        s.flush()
        with pytest.raises(HTTPException) as e:
            edit_repository(rid, RepositoryPatch(bucket="other-bucket"), R(), s, P())
        assert e.value.status_code == 409
        with pytest.raises(HTTPException) as e:
            delete_repository(rid, R(), s, P())
        assert e.value.status_code == 409

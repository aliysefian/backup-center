import sqlite3
import threading

import pytest

from backup_center.core import config
from backup_center.core.db import session_scope
from backup_center.models import Source
from backup_center.services import metadata_backup as mb


@pytest.fixture()
def enabled(env, tmp_path, monkeypatch):
    key = tmp_path / "offsite_key"
    key.write_text("ab" * 32)
    monkeypatch.setenv("BC_OFFSITE_KEY_FILE", str(key))
    monkeypatch.setenv("BC_METADATA_BACKUP_DIR", str(tmp_path / "meta-backups"))
    monkeypatch.setenv("BC_SECRETS_DIR", str(tmp_path / "secrets"))
    config.reset_settings_cache()
    return config.get_settings()


def test_disabled_by_default_and_without_key_nothing_breaks(env):
    assert mb.status(env)["enabled"] is False and mb.due(env) is False
    with pytest.raises(mb.MetadataBackupError):
        mb.create(env)


def test_missing_key_reports_not_ready_without_raising(enabled, monkeypatch, tmp_path):
    monkeypatch.setenv("BC_OFFSITE_KEY_FILE", str(tmp_path / "nope"))
    config.reset_settings_cache()
    st = config.get_settings()
    assert mb.status(st)["key_readable"] is False and mb.due(st) is False


def test_backup_restore_round_trip(enabled, source, tmp_path):
    side = mb.create(enabled)
    assert side["counts"]["sources"] == 1 and side["schema_revision"]
    assert "sign" in side["secret_files"]  # names only, never contents
    files = list((tmp_path / "meta-backups").glob("*.bcmeta"))
    assert len(files) == 1
    raw = files[0].read_bytes()
    assert raw.startswith(b"BCENC1") and b"SQLite format" not in raw  # encrypted, not a raw copy
    out = tmp_path / "restored.db"
    res = mb.restore(enabled, files[0], out)
    assert res["counts"]["sources"] == 1
    con = sqlite3.connect(out)
    assert con.execute("select id from sources").fetchone()[0] == source.id
    with pytest.raises(mb.MetadataBackupError, match="already exists"):
        mb.restore(enabled, files[0], out)  # never overwrites


def test_backup_is_consistent_while_writing(enabled, source, tmp_path):
    stop = threading.Event()

    def writer():
        i = 0
        while not stop.is_set():
            with session_scope() as s:
                s.get(Source, source.id).health_detail = {"n": i}
            i += 1

    t = threading.Thread(target=writer)
    t.start()
    try:
        side = mb.create(enabled)
    finally:
        stop.set()
        t.join()
    assert side["counts"]["sources"] == 1


def test_corrupt_or_wrong_key_is_rejected(enabled, source, tmp_path, monkeypatch):
    mb.create(enabled)
    f = next((tmp_path / "meta-backups").glob("*.bcmeta"))
    data = bytearray(f.read_bytes())
    data[100] ^= 1
    bad = tmp_path / "bad.bcmeta"
    bad.write_bytes(bytes(data))
    with pytest.raises(mb.MetadataBackupError, match="cannot decrypt"):
        mb.restore(enabled, bad, tmp_path / "x.db")
    assert not (tmp_path / "x.db").exists() and not list(tmp_path.glob(".x.db*"))
    (tmp_path / "offsite_key").write_text("cd" * 32)
    with pytest.raises(mb.MetadataBackupError, match="cannot decrypt"):
        mb.restore(enabled, f, tmp_path / "y.db")


def test_retention_of_copies_and_due(enabled, source, tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    monkeypatch.setenv("BC_METADATA_BACKUP_KEEP", "2")
    config.reset_settings_cache()
    st = config.get_settings()
    base = datetime(2026, 1, 1, tzinfo=UTC)
    for i in range(4):
        mb.create(st, now=base + timedelta(days=i))
    names = sorted(p.name for p in (tmp_path / "meta-backups").iterdir())
    assert len(names) == 4 and sum(n.endswith(".bcmeta") for n in names) == 2  # two archives + two sidecars
    assert mb.due(st, base + timedelta(days=3, hours=1)) is False
    assert mb.due(st, base + timedelta(days=5)) is True


def test_backup_dir_inside_data_dir_is_refused(env, tmp_path, monkeypatch):
    key = tmp_path / "k"
    key.write_text("ab" * 32)
    monkeypatch.setenv("BC_OFFSITE_KEY_FILE", str(key))
    monkeypatch.setenv("BC_METADATA_BACKUP_DIR", str(env.data_dir / "backups"))
    config.reset_settings_cache()
    with pytest.raises(mb.MetadataBackupError, match="outside the data directory"):
        mb.create(config.get_settings())


def test_scheduler_maintenance_takes_backup_once_per_interval(enabled, source, tmp_path):
    from backup_center.scheduler.service import Scheduler

    sch = Scheduler()
    sch.maintenance()
    sch.maintenance()  # not due again within the interval
    assert len(list((tmp_path / "meta-backups").glob("*.bcmeta"))) == 1


def _seed_secrets(env):
    d = env.data_dir / "secrets" / "prod-test"
    d.mkdir(parents=True)
    (d / "id_ed25519").write_text("PRIVATE KEY MATERIAL")
    (env.data_dir / "secrets" / "_notify").mkdir()
    (env.data_dir / "secrets" / "_notify" / "smtp").write_text("hunter2")
    (env.data_dir / "secrets" / "link").symlink_to("/etc/passwd")  # must never be followed


def test_secrets_archive_round_trip_without_plaintext(enabled, source, tmp_path):
    _seed_secrets(enabled)
    side = mb.create(enabled)
    info = side["secrets_archive"]
    assert sorted(info["files"]) == ["_notify/smtp", "prod-test/id_ed25519"]
    archive = tmp_path / "meta-backups" / info["file"]
    assert b"PRIVATE KEY MATERIAL" not in archive.read_bytes()
    assert b"PRIVATE KEY MATERIAL" not in (tmp_path / "meta-backups" / f"{side['file']}.json").read_bytes()  # sidecar lists names only
    out = tmp_path / "restored-secrets"
    assert mb.restore_secrets(enabled, archive, out)["files"] == 2
    assert (out / "prod-test" / "id_ed25519").read_text() == "PRIVATE KEY MATERIAL"
    assert oct((out / "prod-test" / "id_ed25519").stat().st_mode & 0o777) == "0o600"
    assert not (out / "link").exists()
    with pytest.raises(mb.MetadataBackupError, match="already exists"):
        mb.restore_secrets(enabled, archive, out)
    assert not list((tmp_path / "meta-backups").glob(".*"))  # no temp leftovers


def test_secrets_archive_rejects_path_traversal(enabled, tmp_path):
    import io
    import tarfile

    from backup_center.services.metadata_backup import SECRETS_AAD, _key, _write_encrypted

    tar_path = tmp_path / "evil.tgz"
    with tarfile.open(tar_path, "w:gz") as tf:
        info = tarfile.TarInfo("../escape")
        info.size = 1
        tf.addfile(info, io.BytesIO(b"x"))
    evil = tmp_path / "evil.bcsec"
    _write_encrypted(tar_path, evil, _key(enabled), SECRETS_AAD)
    with pytest.raises(mb.MetadataBackupError, match="unsafe entry"):
        mb.restore_secrets(enabled, evil, tmp_path / "out")
    assert not (tmp_path / "out").exists() and not (tmp_path / "escape").exists()


def test_old_archives_pruned_with_their_secrets(enabled, source, tmp_path, monkeypatch):
    from datetime import UTC, datetime, timedelta

    _seed_secrets(enabled)
    monkeypatch.setenv("BC_METADATA_BACKUP_KEEP", "1")
    config.reset_settings_cache()
    st = config.get_settings()
    base = datetime(2026, 1, 1, tzinfo=UTC)
    for i in range(3):
        mb.create(st, now=base + timedelta(days=i))
    assert len(list((tmp_path / "meta-backups").glob("secrets-*.bcsec"))) == 1


def test_offsite_copy_uploads_encrypted_archives(enabled, source, tmp_path, monkeypatch):
    import boto3
    from moto import mock_aws

    from backup_center.models import StorageRepository

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "k")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "s")
    _seed_secrets(enabled)
    with mock_aws():
        boto3.client("s3", region_name="us-east-1").create_bucket(Bucket="meta-offsite")
        with session_scope() as s:
            s.add(StorageRepository(name="o1", provider="aws", bucket="meta-offsite", region="us-east-1", enabled=True))
        side = mb.create(enabled)
        assert mb.offsite_copy(enabled, side) == []
        keys = [o["Key"] for o in boto3.client("s3", region_name="us-east-1").list_objects_v2(Bucket="meta-offsite")["Contents"]]
        assert len(keys) == 2 and all("/metadata-v1/" in k for k in keys)
        with session_scope() as s:
            s.add(StorageRepository(name="broken", provider="aws", bucket="does-not-exist", region="us-east-1", enabled=True))
        assert mb.offsite_copy(enabled, side) == ["broken"]  # one failing repository is reported, the other still succeeded

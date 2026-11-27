import gzip
import hashlib
import io
import tarfile
import zipfile

from backup_center.core.logging import redact
from backup_center.verification import manifest as mf
from backup_center.verification.archives import verify_archive
from backup_center.verification.checksums import compare_inventories, parse_sha256sum_output, sha256_file, walk_empty_dirs, walk_files


def test_sha256_streaming(tmp_path):
    p = tmp_path / "f"
    data = b"x" * (3 * 1024 * 1024 + 17)
    p.write_bytes(data)
    assert sha256_file(p) == hashlib.sha256(data).hexdigest()


def test_parse_sha256sum_with_escapes():
    h = "a" * 64
    out = parse_sha256sum_output(f"{h}  plain.txt\n\\{h}  we\\nird\\\\name\n")
    assert out == {"plain.txt": h, "we\nird\\name": h}


def test_compare_inventories_detects_everything():
    src = {"a": (1, "h1"), "b": (2, "h2"), "c": (3, "h3")}
    dst = {"a": (1, "h1"), "b": (9, "h2"), "d": (1, "x"), "c": (3, "BAD")}
    d = compare_inventories(src, dst)
    assert d.missing == [] and d.unexpected == ["d"] and d.size_mismatch == ["b"] and d.hash_mismatch == ["c"]
    assert not d.ok
    assert compare_inventories(src, dict(src)).ok
    assert compare_inventories(src, {"a": (1, "h1")}).missing == ["b", "c"]


def test_walk_files_ignores_symlinks_and_partials(tmp_path):
    (tmp_path / "d").mkdir()
    (tmp_path / "d" / "ü-файл.txt").write_text("hi")
    (tmp_path / ".rsync-partial").mkdir()
    (tmp_path / ".rsync-partial" / "junk").write_text("x")
    (tmp_path / "empty").mkdir()
    (tmp_path / "l").symlink_to(tmp_path / "d")
    assert [f.path for f in walk_files(tmp_path)] == ["d/ü-файл.txt"]
    assert walk_empty_dirs(tmp_path) == ["empty"]


def test_manifest_signature_and_tamper_detection(env, tmp_path):
    m = mf.build_manifest(job_id="j", source_id="s", created_at=__import__("datetime").datetime.now(__import__("datetime").UTC), consistency_mode="best_effort",
                          guarantees="g", config_revision=1, files=[{"path": "databases/a.dump", "size_bytes": 1, "source_sha256": "a" * 64, "destination_sha256": "a" * 64, "verified": True}],
                          verification={"checksum_passed": True}, resources=[], storage_mode="restic", warnings=[])  # fmt: skip
    sha = mf.write_manifest(tmp_path, m)
    assert len(sha) == 64
    data, ok = mf.load_and_verify(tmp_path)
    assert ok and data["schema_version"] == 1
    assert (tmp_path / "checksums.sha256").read_text().strip() == f"{'a' * 64}  databases/a.dump"
    # tamper with the manifest
    t = (tmp_path / "manifest.json").read_text().replace('"verified": true', '"verified": false')
    (tmp_path / "manifest.json").write_text(t)
    _, ok2 = mf.load_and_verify(tmp_path)
    assert not ok2


def _tgz(path, n=3):
    with tarfile.open(path, "w:gz") as tf:
        for i in range(n):
            data = f"file {i}".encode() * 1000
            ti = tarfile.TarInfo(f"f{i}.txt")
            ti.size = len(data)
            tf.addfile(ti, io.BytesIO(data))


def test_archive_verification(tmp_path):
    good = tmp_path / "ok.tar.gz"
    _tgz(good)
    assert verify_archive(good)[0] == "passed"
    bad = tmp_path / "bad.tar.gz"
    bad.write_bytes(good.read_bytes()[:-40])  # truncated
    assert verify_archive(bad)[0] == "failed"
    z = tmp_path / "a.zip"
    with zipfile.ZipFile(z, "w") as zf:
        zf.writestr("a", "hello" * 100)
    assert verify_archive(z)[0] == "passed"
    zb = tmp_path / "b.zip"
    raw = bytearray(z.read_bytes())
    raw[40] ^= 0xFF
    zb.write_bytes(raw)
    assert verify_archive(zb)[0] == "failed"
    g = tmp_path / "x.gz"
    g.write_bytes(gzip.compress(b"data" * 100))
    assert verify_archive(g)[0] == "passed"
    unk = tmp_path / "x.rar"
    unk.write_bytes(b"Rar!")
    assert verify_archive(unk)[0] == "not_tested"  # never reported as passed


def test_secret_redaction():
    s = redact("pg_dump failed PGPASSWORD=hunter2 password: s3cret postgresql://u:pw123@host/db Authorization: Bearer abc.def")
    for leaked in ("hunter2", "s3cret", "pw123", "abc.def"):
        assert leaked not in s
    k = redact("-----BEGIN OPENSSH PRIVATE KEY-----\nAAAA\n-----END OPENSSH PRIVATE KEY-----")
    assert "AAAA" not in k

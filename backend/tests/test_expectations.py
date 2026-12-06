from backup_center.backup.expectations import evaluate
from backup_center.core.config import ExpectationsConfig


def inv(n, size=10):
    return {f"f{i}.txt": (size, "1") for i in range(n)}


def codes(fs):
    return sorted(f.code for f in fs)


def test_defaults_flag_only_a_regressed_empty_transfer():
    e = ExpectationsConfig()
    assert evaluate("media", e, inv(5), (5, 50)) == []
    assert codes(evaluate("media", e, {}, (5, 50))) == ["empty_transfer"]


def test_first_run_empty_is_only_a_note():
    fs = evaluate("media", ExpectationsConfig(), {}, None)
    assert [(f.code, f.suspect) for f in fs] == [("empty_source", False)]
    assert evaluate("media", ExpectationsConfig(allow_empty=True), {}, None) == []


def test_thresholds_and_required_paths():
    e = ExpectationsConfig(min_files=10, min_bytes=1000, required_paths=["uploads", "db.sqlite"])
    files = {"uploads/a.jpg": (5, "1"), "other.txt": (5, "1")}
    assert codes(evaluate("m", e, files, None)) == ["below_min_bytes", "below_min_files", "missing_required_path"]
    ok = {"uploads/a.jpg": (600, "1"), "db.sqlite": (600, "1"), **inv(10)}
    assert evaluate("m", e, ok, None) == []


def test_required_path_must_match_whole_segment():
    e = ExpectationsConfig(required_paths=["up"])
    assert codes(evaluate("m", e, {"uploads/a": (1, "1")}, None)) == ["missing_required_path"]


def test_shrink_against_previous():
    e = ExpectationsConfig(max_shrink_percent=30)
    assert evaluate("m", e, inv(8), (10, 100)) == []  # 20% fewer files, same size per file: files 20%, bytes 20%
    assert codes(evaluate("m", e, inv(6), (10, 100))) == ["shrunk_bytes", "shrunk_files"]
    assert evaluate("m", e, inv(20), (10, 100)) == []  # growth is fine
    assert evaluate("m", e, inv(1), None) == []  # no baseline, no shrink check


def _snap(s, source_id, n, days_ago, expectations=None, files=0):
    from datetime import timedelta

    from backup_center.models import Snapshot, SnapshotFile
    from backup_center.models.base import utcnow

    snap = Snapshot(source_id=source_id, job_id=f"job-{n}", created_at=utcnow() - timedelta(days=days_ago), storage_mode="filesystem",
                    verified_path=f"x/{n}", logical_size=files * 10, file_count=files, status="verified",
                    verification={"expectations": expectations} if expectations else {})
    s.add(snap)
    s.flush()
    s.bulk_insert_mappings(SnapshotFile, [{"snapshot_id": snap.id, "path": f"media/f{i}", "resource": "media", "size_bytes": 10, "sha256": None} for i in range(files)])
    return snap.id


def test_previous_baseline_uses_newest_published_snapshot(env, source):
    from backup_center.backup.pipeline import _previous_baseline
    from backup_center.core.db import session_scope

    assert _previous_baseline(source.id) == {}
    with session_scope() as s:
        _snap(s, source.id, 1, 3, files=5)
        _snap(s, source.id, 2, 1, files=7)
    assert _previous_baseline(source.id) == {"media": (7, 70)}


def test_preview_ignores_suspect_snapshot_as_basis(env, source):
    from backup_center.core.config import get_settings
    from backup_center.core.db import session_scope
    from backup_center.services.retention import preview

    with session_scope() as s:
        old = [_snap(s, source.id, i, 10 + i, files=5) for i in range(3)]
        bad = _snap(s, source.id, 9, 0, expectations={"status": "suspect", "findings": []}, files=0)
    pv = preview(get_settings(), source.id)
    assert pv["suspect_snapshots"] == [bad]
    kept = {k["id"] for k in pv["keep"]}
    assert set(old) <= kept  # the default policy keeps every clean day; the empty backup evicted nothing

from datetime import timedelta

from conftest import login

from backup_center.core.db import session_scope
from backup_center.models import Job, ReplicationJob, Snapshot, SnapshotFile, StorageRepository
from backup_center.models.base import utcnow
from backup_center.services import retention


def _snap(s, source_id, n, days_ago, files=3):
    snap = Snapshot(source_id=source_id, job_id=f"job-{n}", created_at=utcnow() - timedelta(days=days_ago), storage_mode="filesystem",
                    verified_path=f"x/{n}", logical_size=100 * files, file_count=files, status="verified")
    s.add(snap)
    s.flush()
    s.bulk_insert_mappings(SnapshotFile, [{"snapshot_id": snap.id, "path": f"media/f{i}.txt", "resource": "media", "size_bytes": 100, "sha256": None} for i in range(files)])
    return snap.id


def test_inventory_and_empty_reason(client, source):
    admin = login(client, "admin")
    with session_scope() as s:
        full = _snap(s, source.id, 1, 1)
        empty = _snap(s, source.id, 2, 0, files=0)
    inv = client.get(f"/api/v1/snapshots/{full}/inventory", headers=admin).json()
    assert inv["resources"] == [{"name": "media", "files": 3, "bytes": 300, "previous": None, "expected": None}] and "plain files" in inv["storage_note"]
    r = client.get(f"/api/v1/snapshots/{full}/files", params={"q": "zzz"}, headers=admin).json()
    assert r["total"] == 0 and "contains 'zzz'" in r["empty_reason"] and "not file contents" in r["empty_reason"]
    r = client.get(f"/api/v1/snapshots/{empty}/files", headers=admin).json()
    assert "no indexed files" in r["empty_reason"]
    assert "empty_reason" not in client.get(f"/api/v1/snapshots/{full}/files", headers=admin).json()


def test_preview_flags_only_copy_and_reports_offsite(env, source):
    from backup_center.core.config import get_settings

    with session_scope() as s:
        ids = [_snap(s, source.id, i, i + 40) for i in range(3)]  # all far outside a 1-day policy
        recent = _snap(s, source.id, 9, 0)
        repo = StorageRepository(name="offsite-a", provider="aws", bucket="b", region="us-east-1", enabled=True)
        s.add(repo)
        s.flush()
        s.add(ReplicationJob(repository_id=repo.id, snapshot_id=ids[0], state="COMPLETED"))
        s.add(ReplicationJob(repository_id=repo.id, snapshot_id=ids[1], state="COMPLETED"))
        cfg = dict(source.model_dump(mode="json"))
        from backup_center.models import Source

        s.get(Source, source.id).config = {**cfg, "retention": {"daily": 1, "weekly": 0, "monthly": 0, "yearly": 0}}
    pv = retention.preview(get_settings(), source.id)
    by_id = {r["id"]: r for r in pv["remove"]}
    assert by_id[ids[0]]["offsite"] == ["offsite-a"] and by_id[ids[0]]["only_copy"] is False
    assert by_id[ids[2]]["only_copy"] is True
    assert pv["warnings"] and "no completed offsite copy" in pv["warnings"][0] and "1 of 3" in pv["warnings"][0]
    assert recent in {k["id"] for k in pv["keep"]}


def test_apply_reports_maintenance_details(env, source):
    from backup_center.core.config import get_settings
    from backup_center.models import Source

    with session_scope() as s:
        old = _snap(s, source.id, 1, 60)
        _snap(s, source.id, 2, 0)
        s.add(Job(id="bk1", source_id=source.id, kind="backup", trigger="scheduled", state="COMPLETED", finished_at=utcnow(), snapshot_id=None))
        s.get(Source, source.id).config = {**source.model_dump(mode="json"), "retention": {"daily": 1, "weekly": 0, "monthly": 0, "yearly": 0}}
    res = retention.apply_retention(get_settings(), source.id, actor="test", prune=False)
    assert res["maintenance"] is True and res["removed"] == [old]
    assert res["reclaimed_logical_bytes"] == 300 and res["removed_details"][0]["only_copy"] is True
    assert res["preceding_backup"]["job_id"] == "bk1" and res["preceding_backup"]["trigger"] == "scheduled"


def test_inventory_shows_expected_vs_observed(client, source):
    from backup_center.models import Source

    admin = login(client, "admin")
    cfg = source.model_dump(mode="json")
    cfg["directories"] = [{**cfg["directories"][0], "name": "media", "expectations": {"min_files": 10, "max_shrink_percent": 20, "action": "warn"}}] + cfg["directories"][1:]
    with session_scope() as s:
        s.get(Source, source.id).config = cfg
        old = _snap(s, source.id, 1, 3, files=10)
        new = _snap(s, source.id, 2, 0, files=3)
        s.get(Snapshot, new).verification = {"expectations": {"status": "suspect", "findings": [{"resource": "media", "code": "below_min_files", "message": "media: 3 files, expected at least 10", "suspect": True}]}}
    inv = client.get(f"/api/v1/snapshots/{new}/inventory", headers=admin).json()
    media = next(r for r in inv["resources"] if r["name"] == "media")
    assert media["files"] == 3 and media["previous"] == {"files": 10, "bytes": 1000} and inv["previous_snapshot_id"] == old
    assert media["expected"] == {"min_files": 10, "max_shrink_percent": 20}  # defaults are not echoed back
    assert inv["expectations"]["status"] == "suspect" and inv["expectations"]["findings"][0]["code"] == "below_min_files"
    first = client.get(f"/api/v1/snapshots/{old}/inventory", headers=admin).json()
    assert first["previous_snapshot_id"] is None and first["resources"][0]["previous"] is None and first["expectations"] is None

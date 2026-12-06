"""Release rules that need no running stack: migrations are documented, there is one head, and the gate checker is strict."""

import importlib.util
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
VERSIONS = ROOT / "backend" / "migrations" / "versions"


def _checker():
    spec = importlib.util.spec_from_file_location("check_release_evidence", ROOT / "infrastructure" / "scripts" / "check_release_evidence.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _revisions() -> list[str]:
    return sorted(re.search(r"""^revision = ["']([^"']+)["']""", f.read_text(), re.M).group(1) for f in VERSIONS.glob("[0-9]*.py"))


def test_single_alembic_head_and_no_gaps():
    revs = _revisions()
    assert _checker().alembic_head(VERSIONS) == revs[-1]
    assert revs == [f"{i:04d}" for i in range(1, len(revs) + 1)]


def test_every_migration_is_documented_with_migration_restore_and_rollback():
    notes = (ROOT / "docs" / "UPGRADE_NOTES.md").read_text()
    for rev in _revisions():
        m = re.search(rf"^## {rev} .*?(?=^## |\Z)", notes, re.M | re.S)
        assert m, f"docs/UPGRADE_NOTES.md has no section for migration {rev}"
        for label in ("**Migration:**", "**Restore:**", "**Rollback:**"):
            assert label in m.group(0), f"migration {rev} is missing {label} in docs/UPGRADE_NOTES.md"


def test_migrations_after_0003_refuse_to_downgrade():
    for f in VERSIONS.glob("[0-9]*.py"):
        rev = int(f.name[:4])
        if rev >= 3:
            assert "raise RuntimeError" in f.read_text().split("def downgrade", 1)[1], f"{f.name}: downgrade must refuse (history would be lost)"


def good_evidence():
    return {
        "schema": 1, "git_sha": "abc123", "schema_revision": "0007",
        "tool_versions": {"restic": "restic 0.17.3", "pg_dump": "pg_dump (PostgreSQL) 16.4", "postgresql_restore_server": "postgres (PostgreSQL) 16.4"},
        "backup": {"snapshot_id": "s1", "state": "COMPLETED", "created_during_gate": True},
        "restore": {"verified": True, "databases_restored": ["bookdb"]},
    }


def test_gate_accepts_complete_evidence_and_rejects_each_gap():
    c = _checker()
    assert c.check(good_evidence(), "0007") == []

    def broken(**patch):
        ev = good_evidence()
        for path, value in patch.items():
            node = ev
            *parents, last = path.split(".")
            for p in parents:
                node = node[p]
            node[last] = value
        return ev

    cases = {
        "backup.created_during_gate": False, "backup.state": "FAILED", "backup.snapshot_id": "", "restore.verified": False,
        "restore.databases_restored": [], "tool_versions.restic": "unknown (restic exited 127)", "tool_versions.pg_dump": "", "git_sha": "",
        "schema_revision": "0006",
    }
    for path, value in cases.items():
        assert c.check(broken(**{path: value}), "0007"), f"gate must fail when {path} = {value!r}"


def test_gate_cli_exit_codes(tmp_path, capsys):
    import json

    c = _checker()
    ev = tmp_path / "e.json"
    head = c.alembic_head(VERSIONS)
    ev.write_text(json.dumps({**good_evidence(), "schema_revision": "0001"}))
    assert c.main([str(ev), "--migrations", str(VERSIONS)]) == 1  # tested against an old schema: not the head
    assert "not the alembic head" in capsys.readouterr().err
    ev.write_text(json.dumps({**good_evidence(), "schema_revision": head}))
    assert c.main([str(ev), "--migrations", str(VERSIONS)]) == 0
    assert c.main([str(tmp_path / "missing.json")]) == 1
    assert "GATE FAILED" in capsys.readouterr().err


@pytest.mark.parametrize("name", ["ci.yml", "nightly.yml"])
def test_workflows_are_valid_yaml_and_gate_is_wired(name):
    import yaml

    doc = yaml.safe_load((ROOT / ".github" / "workflows" / name).read_text())
    jobs = doc["jobs"]
    text = (ROOT / ".github" / "workflows" / name).read_text()
    assert "check_release_evidence.py" in text and "release-evidence" in text
    assert any("upload-artifact" in str(step) for job in jobs.values() for step in job.get("steps", []))

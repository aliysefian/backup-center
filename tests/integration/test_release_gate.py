"""Release gate: create a NEW snapshot on the real demo stack, restore it, and write evidence (tested versions included).

Run by CI (`release-gate` and the nightly workflow); the evidence file is then checked by
infrastructure/scripts/check_release_evidence.py, which fails the release when anything is missing.
"""

from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest
from conftest import ROOT, bc, dc, job_info, run_backup, snapshots

pytestmark = pytest.mark.skipif(os.environ.get("DEMO_STACK") != "1", reason="needs the running demo stack (DEMO_STACK=1)")


def _version(*cmd: str, service: str = "worker") -> str:
    res = dc("exec", "-T", service, *cmd, check=False, timeout=120)
    text = (res.stdout or res.stderr).strip().splitlines()
    return text[0] if res.returncode == 0 and text else f"unknown ({cmd[0]} exited {res.returncode})"


def test_new_snapshot_is_restored_and_evidence_recorded():
    started = datetime.now(UTC)
    t0 = time.monotonic()
    before = set(snapshots())
    jid, state = run_backup()
    assert state in ("COMPLETED", "COMPLETED_WITH_WARNINGS"), job_info(jid)
    info = job_info(jid)
    new = [s for s in snapshots() if s not in before]
    assert len(new) == 1, "the gate backup must create exactly one new snapshot"
    verification = info["result"]["verification"]
    assert verification["restore_test_passed"], verification
    restore = bc("restore-test", "--latest")
    assert restore.returncode == 0, restore.stdout + restore.stderr
    restored = [r["database"] for r in info["result"].get("restore", []) if r.get("status") == "passed"]
    revision = _version("python", "-c", "import sqlite3;print(sqlite3.connect('/app/data/metadata.db').execute('select version_num from alembic_version').fetchone()[0])")
    evidence = {
        "schema": 1,
        "generated_at": datetime.now(UTC).isoformat(),
        "git_sha": os.environ.get("GITHUB_SHA") or os.popen(f"git -C {ROOT} rev-parse HEAD").read().strip(),
        "schema_revision": revision,
        "tool_versions": {
            "restic": _version("restic", "version"),
            "pg_dump": _version("pg_dump", "--version"),
            "postgresql_restore_server": _version("postgres", "--version", service="restore-db"),
            "rsync": _version("rsync", "--version"),
        },
        "backup": {"job_id": jid, "snapshot_id": new[0], "state": state, "created_during_gate": True, "started_at": started.isoformat(), "duration_s": round(time.monotonic() - t0, 1)},
        "restore": {"verified": True, "databases_restored": restored, "checks": verification},
    }
    out = Path(os.environ.get("EVIDENCE_DIR", ROOT / "evidence"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "release-evidence.json").write_text(json.dumps(evidence, indent=2, sort_keys=True))

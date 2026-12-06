#!/usr/bin/env python3
"""Release gate: fail unless the evidence file proves a verified restore of a snapshot created during this run.

    check_release_evidence.py evidence/release-evidence.json [--migrations backend/migrations/versions]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path


def alembic_head(versions: Path) -> str:
    revs, downs = set(), set()
    for f in versions.glob("[0-9]*.py"):
        text = f.read_text()
        m = re.search(r"""^revision = ["']([^"']+)["']""", text, re.MULTILINE)
        d = re.search(r"""^down_revision = (?:["']([^"']+)["']|None)""", text, re.MULTILINE)
        if not m:
            raise ValueError(f"{f.name}: cannot read its revision id")
        revs.add(m.group(1))
        if d and d.group(1):
            downs.add(d.group(1))
    heads = revs - downs
    if len(heads) != 1:
        raise ValueError(f"expected exactly one alembic head, found {sorted(heads)}")
    return heads.pop()


def check(ev: dict, head: str | None = None) -> list[str]:
    problems: list[str] = []
    if ev.get("schema") != 1:
        problems.append("unknown evidence schema")
    backup, restore = ev.get("backup") or {}, ev.get("restore") or {}
    if not backup.get("snapshot_id"):
        problems.append("no snapshot id: the gate did not create a snapshot")
    if backup.get("state") not in ("COMPLETED", "COMPLETED_WITH_WARNINGS"):
        problems.append(f"the gate backup ended in state {backup.get('state')!r}")
    if backup.get("created_during_gate") is not True:
        problems.append("the snapshot was not created during this gate run (an old snapshot proves nothing)")
    if restore.get("verified") is not True:
        problems.append("the restore of the new snapshot was not verified")
    if not restore.get("databases_restored"):
        problems.append("no database was restored from the new snapshot")
    versions = ev.get("tool_versions") or {}
    for tool in ("restic", "postgresql_restore_server", "pg_dump"):
        if not versions.get(tool) or str(versions[tool]).lower().startswith("unknown"):
            problems.append(f"tested version of {tool} is not recorded")
    if not ev.get("schema_revision"):
        problems.append("the database schema revision is not recorded")
    elif head and ev["schema_revision"] != head:
        problems.append(f"the tested schema revision {ev['schema_revision']} is not the alembic head {head}")
    if not ev.get("git_sha"):
        problems.append("the tested commit is not recorded")
    return problems


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("evidence", type=Path)
    ap.add_argument("--migrations", type=Path, default=Path("backend/migrations/versions"))
    args = ap.parse_args(argv)
    if not args.evidence.is_file():
        print(f"GATE FAILED: {args.evidence} does not exist", file=sys.stderr)
        return 1
    head = alembic_head(args.migrations) if args.migrations.is_dir() else None
    problems = check(json.loads(args.evidence.read_text()), head)
    for p in problems:
        print(f"GATE FAILED: {p}", file=sys.stderr)
    if not problems:
        print("release gate passed: a snapshot created in this run was restored and verified")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

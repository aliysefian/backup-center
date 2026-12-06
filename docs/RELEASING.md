# Releasing: the deployment gate

A green unit-test run is not a release gate: the data must be recoverable. A release is acceptable only when all of this holds.

1. **CI is green**: backend (ruff, mypy, pytest), frontend (lint, typecheck, vitest, build, Playwright with mocked API), compose config, image build and the dependency/image scans.
2. **Real-stack integration** (`integration-and-e2e-smoke`): the demo stack with real SSH, PostgreSQL, rsync and restic runs every failure scenario (corruption, low disk, missing mount, bad host key, interrupted transfer, worker restart and crash, retention, rebuild without Backup Center).
3. **Release gate** (`tests/integration/test_release_gate.py` + `infrastructure/scripts/check_release_evidence.py`): the gate creates a **new** snapshot, restores it (restore test of every database) and writes `evidence/release-evidence.json`. The checker fails the job unless the file proves
   * the snapshot was created during this run (an old snapshot proves nothing),
   * its restore was verified and at least one database was restored,
   * the tested versions of **restic**, **pg_dump** and the **restore PostgreSQL server**, the **database schema revision** (it must equal the Alembic head) and the **commit** are recorded.
   The evidence is uploaded as an artifact and kept for 90 days, so drill results can be reviewed later.
4. **Migrations are documented**: every Alembic revision has a Migration / Restore / Rollback section in [UPGRADE_NOTES.md](UPGRADE_NOTES.md) (`backend/tests/test_release_rules.py` fails the build otherwise), there is a single head, and downgrades refuse so history is never silently dropped. A change to a storage format (snapshot layout, offsite object format, manifest schema) additionally needs a migration path for existing data and a tested restore of data written by the previous version, stated in the release notes.

The `nightly` workflow repeats the full integration suite and the gate every night and keeps its evidence, so a regression in restore or recovery shows up the next morning, not at the next release.

What the gate does **not** cover: your production server, your offsite provider, real network failure, and disks failing. Keep doing the monthly checks in [OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md) and the offsite recovery drills (every 30 days, automatic).

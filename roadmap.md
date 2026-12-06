# Backup Center roadmap

This is a prioritized plan, not a list of implemented features. Start with data
survival and a proven restore; expand the UI and supported workloads afterward.
Priority reflects risk reduction, not estimated effort. Revisit the order after
each recovery drill. No delivery dates are implied.

## Current baseline

The product already pulls PostgreSQL dumps and directory trees over SSH, checks
transfers and hashes, tests database restores, publishes snapshots to restic or
the filesystem, and provides scheduling, retention, recovery exports, alerts,
and a web UI. See [README.md](README.md) and
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). Build on these paths rather than
creating a second backup engine.

Important limits today: the backup host is a single point of failure; offsite
copies, metadata backup, and secret escrow require operator-run procedures;
there is no independent immutable copy; and a valid snapshot may still omit
data the operator intended to protect. The current restore test proves a dump
loads, not that the whole application can be recovered. See
[docs/DISASTER_RECOVERY.md](docs/DISASTER_RECOVERY.md) and
[docs/RESTORE_GUIDE.md](docs/RESTORE_GUIDE.md).

## P0: Make backups survivable and trustworthy

**Status (December 2026).** P0 is built: offsite copies as an encrypted S3 archive with lag and staleness alerts (restic-to-restic copy was deliberately not built), opt-in encrypted metadata and secrets backups with an offsite copy, completeness checks, and per-source RPO/RTO with recovery-drill evidence. P1 is built: job, snapshot and retention views (item 5); per-source alerts, quiet hours, escalation, incidents and an external heartbeat (6); coverage preview, setup status, storage health and a maintenance window (7); and a release gate with retained evidence, nightly drill and migration documentation rules (8). Not done: scheduled drills against a real PostgreSQL server in the demo stack's offsite path (the offsite recovery test stubs the restore), observed RPO/RTO history over time, intraday retention, and the CI workflow changes have not been executed on a runner yet.

### 1. Managed offsite copies

- Add a per-source replication target and a separate, least-privilege credential.
  Start with restic-to-restic copy; specify a separate workflow for filesystem
  mode. Never give the production server access to the offsite destination.
- Copy only published snapshots, record each copied snapshot ID, retry failed
  transfers, and expose replication lag and errors in the UI and alerts. Give
  the destination its own retention policy so local pruning does not silently
  prune the only remote copy.
- Support a destination whose existing backups cannot be deleted with the
  credentials used for uploading (for example append-only storage or object
  lock). Document the administrator's separate delete/expiry path and the
  remaining threat if the local host or its credentials are compromised.
- **Done when:** an automated test destroys the local repository, restores a
  recent snapshot from the offsite copy with only escrowed credentials, and
  verifies files and a database restore. A failed transfer raises an alert;
  no UI state calls a snapshot offsite-protected until the remote check passes.

### 2. Protect the metadata database and recovery secrets

- Schedule SQLite's online backup API (not a raw copy of the active database),
  validate the result, encrypt the archive, and send it off the host. Include
  the needed source configuration and uploaded credential files in the recovery
  design without placing plaintext secrets in a downloadable UI bundle.
- Add a setup checklist for escrow of the restic password, manifest signing
  key, and offsite credentials. Report the age of the latest verified metadata
  copy. Treat secret recovery as a separate access-controlled procedure.
- **Done when:** a clean host can reconstruct users, schedules, audit history,
  source configuration, and the snapshot index from a tested metadata backup.
  Repeat the drill without metadata using `admin rebuild-index` to prove the
  documented fallback, and record what that fallback cannot recover.

### 3. Guard against silently incomplete backups

- Add optional per-source expectations: required database and directory names,
  minimum file count/bytes for selected trees, and required sentinel paths or
  SQL checks. Store expectations with the source revision and show expected vs.
  observed counts and sizes on each backup job and snapshot.
- If a required resource disappears or falls below its configured minimum,
  fail or quarantine the run before publication. Make first-run empty sources
  explicit so a legitimate empty directory is not treated as an error.
- Before automatic retention, compare the newest verified snapshot against
  expectations and a previously protected snapshot. Stop and alert on an
  unexpected collapse or missing required data; do not expire history until
  an operator resolves the anomaly. Keep the existing last-known-good and
  pinned-snapshot protections.
- **Done when:** an integration test simulates an empty or wrongly excluded
  source after a healthy run; the old snapshot remains recoverable, the new
  run cannot be called healthy, and retention cannot remove the prior good
  copy. Noisy thresholds can be tuned per source without weakening defaults.

### 4. Prove recovery and measure it

- Define an RPO (maximum acceptable data age) and RTO (time to recover) per
  source. Alert independently when the latest verified *local* or *offsite*
  snapshot exceeds its target. Show last successful backup, restore test,
  repository check, offsite copy, and full recovery drill with distinct times.
- Provide a guided, isolated recovery drill that restores a selected snapshot,
  runs configured application-level checks, measures duration, and stores an
  auditable result. Keep production restores manual and reviewed.
- **Done when:** the demo stack regularly restores from the offsite copy on a
  fresh environment, checks database contents and sample files, and publishes
  the observed RPO/RTO. A failed drill pages the operator instead of leaving
  the last successful backup shown as fully protected.

## P1: Make daily operations understandable

### 5. Connect jobs, snapshots, files, and retention in the UI

- On a retention job, show the successful scheduled backup that preceded it,
  snapshots kept/expired, and bytes reclaimed. Label retention as maintenance:
  its completion does not mean a new backup was created.
- On the source and snapshot pages, show the current file count, top-level
  database/directory inventory, storage mode, and a direct link to the file
  browser. Explain that restic stores content in `repositories/` while
  `verified/` contains metadata. Show why a file search returns no results.
- Show a before/after retention preview with full snapshot IDs, protected
  reasons, offsite status, and a warning when removing the only copy of a
  required historical point. Keep destructive changes auditable.
- **Done when:** an operator can answer "Was there a backup last night?",
  "Which files are in it?", and "Which copies will retention delete?" from
  the UI without interpreting raw job logs.

### 6. Better alert routing and failure diagnosis

- Add per-source alerts for missed schedules, repeated warnings, unexpectedly
  shrinking backups, missed replication, stale metadata copies, failed
  recovery drills, and repeated repository-check failures. Support a quiet
  period and escalation after an unacknowledged failure.
- Provide a concise incident view with the failed stage, source, snapshot,
  actionable error, last good copy, and recommended next check. Keep an
  external heartbeat check: the application cannot alert when its entire host
  is down.
- **Done when:** fault-injection tests cover each alert, its resolution, and
  deduplication; alerts do not expose credentials or file contents.

### 7. Safer setup and storage operations

- Validate configured remote paths, database access, excludes, free space,
  restore-server compatibility, and offsite connectivity before enabling a
  source schedule. Offer a first-run preview of the files and databases that
  will be captured, with explicit confirmation of coverage.
- Put mount identity and capacity checks in a single storage health view;
  warn if backup data, metadata, or escrow are still on only one host. Provide
  supported maintenance windows for heavy prune and full repository checks.
- **Done when:** setup catches a wrong path, empty transfer caused by an
  exclude, missing mount, and unreachable offsite target before declaring a
  source protected.

### 8. Test the actual deployment continuously

- Run a smaller demo-stack backup/restore test in CI for each release, and a
  scheduled longer test for interrupted jobs, retention, replication, disk
  failure, corrupted packs, and rebuilding a fresh host. Keep mocked UI tests
  for interaction coverage but exercise the same API and data paths as users.
- Record tested repository and PostgreSQL versions and require migration,
  restore, and rollback instructions before shipping a storage format change.
- **Done when:** a release cannot pass its gate without a verified restore
  from a newly created snapshot, and drill results are retained for review.

## P2: Expand coverage after P0 and P1

### 9. PostgreSQL point-in-time recovery (optional)

Evaluate base backups plus WAL archiving for sources whose RPO cannot tolerate
daily dumps. This is a separate recovery model: plan WAL retention, timeline
selection, a consistent base backup, storage growth, and full restore drills.
Keep the existing logical dumps for portability. Do not market PITR until a
drill can recover to a chosen timestamp on a fresh PostgreSQL instance.

### 10. More workloads and access methods

Choose the next database or storage provider from actual operator demand.
Each provider needs a consistency model, credential boundary, retention and
verification rules, and a restore test before appearing as "protected".
Consider API tokens or SSO only with scoped roles, rotation, auditability, and
tests for expired and revoked access. Avoid adding providers that can capture
data but cannot prove a restore.

### 11. Scale only when recovery requirements demand it

Measure repository size, job duration, SQLite contention, and restore time
first. If multi-host workers are needed, design shared job state and safe
per-source locking without putting SQLite on a network filesystem. Preserve
the one-host deployment as the simple option.

## Delivery order and release gate

1. Establish an offsite copy and perform a restore on another host (P0.1).
2. Protect metadata and escrow secrets, then repeat the rebuild drill (P0.2).
3. Add source expectations and retention safety tests (P0.3).
4. Put RPO/RTO and recovery-drill evidence in the UI (P0.4), then address P1.

For every milestone, require a documented failure mode, an integration test
that proves the promised recovery, and a tested operator procedure. A green
backup job by itself is not a release gate; the data must be recoverable.

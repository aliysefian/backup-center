# Integrity verification

A backup is worth only what has been proven about it. Backup Center runs a staged verification and records the result per resource. This page explains exactly what each level proves and does not prove, what the statuses and final job states mean, and how to read the UI.

## 1. The six levels

Levels 1 to 5 are the columns of the per-resource matrix (Integrity page, `job_resources`): Transfer, SHA-256, Archive, Restore, Application. Level 6 is verification of what is stored at rest. The numbering is a documentation convention; the code itself names "Level 4" (restore) and "Level 5" (application checks).

| Level | Column / stage | What runs | Proves | Does not prove |
| --- | --- | --- | --- | --- |
| 1 Transfer (`CHECKSUM_VERIFICATION`) | `transfer` | Files: `rsync --list-only` inventory of the source versus the local mirror (file set, and sizes; each toggle `verify_file_count`, `verify_file_size`). Dumps: local file exists and has the size measured on the source | everything that should have arrived did, with the same size | content equality; that is level 2 |
| 2 SHA-256 | `sha256` | Dumps: `sha256sum` on the production host after the dump versus SHA-256 of the pulled copy. Directories: `sha256sum` on the production host (`xargs -0 -r sha256sum`) versus the local SHA-256 of every mirrored file. Also: dump files start with the `PGDMP` magic; no symlink in a mirror points outside it | bytes on the backup server equal bytes read on the source, no corruption in transit or on the local disk at that moment | that the source data was correct or consistent; for `tunnel` mode the "source" hash is computed on the local copy, so transit is not independently checked; unstable files are excluded (see below) |
| 3 Archive | `archive` | Database dumps: `pg_restore --list` (TOC readable, not empty). Archives found in directories (`.tar .tar.gz .tgz .tar.bz2 .tbz2 .tar.xz .txz .gz .bz2 .xz .zip .dump .backup .pgdump .sql`): tar members are read through, gzip/bz2/xz are fully decompressed, zip CRCs tested (`testzip`), PostgreSQL archives listed | archives are structurally readable end to end | that their content is meaningful; plain `.sql` files cannot be validated. Archives of an unsupported or unverifiable format are not verified: the directory's `archive` status is `not_tested` (none verified) or `warning` (some verified, some not) and the files are listed in the resource details; this does not add a job-level warning |
| 4 Restore (`RESTORE_TEST`) | `restore` | Each dump is restored with `pg_restore --exit-on-error --no-owner --no-privileges` into a uniquely named temporary database on the isolated `restore-db`, which is dropped afterwards | the dump loads into an empty PostgreSQL of at least the same major version with the required extensions available | production roles, ownership, privileges, globals, grants, or that the application works ([RESTORE_GUIDE.md](RESTORE_GUIDE.md#5-manual-full-recovery-validation)) |
| 5 Application | `application` | Your configured `required_schemas`, `required_tables`, `required_extensions`, `min_row_counts`, `queries`, `media_references` against the restored copy (read-only transaction) | the restored data satisfies the invariants you wrote down | anything you did not write a check for |
| 6 At rest | repository checks, re-verification | `restic check` at three depths, re-hash of every file against the signed manifest, manifest signature check | stored data has not rotted or been modified since publication (to the depth selected) | the original source's correctness |

## 2. Statuses

Every matrix cell holds one of:

| Status | Meaning |
| --- | --- |
| `passed` | the check ran and succeeded |
| `failed` | the check ran and failed |
| `pending` | not reached (yet); for example the job stopped earlier |
| `not_tested` | the check was skipped by configuration or has nothing to run with (for example restore test disabled; no application checks configured; archive verification disabled) |
| `not_applicable` | the check does not apply to this resource kind (restore and application for directories and the globals file; archive for globals) |
| `warning` | partially verified: some archives in the directory were verified and others have an unsupported format, or some files were unstable |

Why **Not Tested is never Passed**: absence of a check is not evidence. The code stores `not_tested` explicitly, the manifest `verification.restore_test_status` is `not_tested` (not `passed`) when the restore test was disabled, and the UI colours only `passed` green. `not_tested`, `pending` and `not_applicable` are neutral grey, `warning` amber, `failed` red. The Overview protection status is `protected` only when the latest snapshot is fresh **and** its restore test passed; a fresh snapshot without a passed restore test is `unproven`, a stale or currently failing source is `at_risk`, and a source without a snapshot is `unprotected`. "Fresh" means younger than `BC_FRESHNESS_HOURS` (30).

Per-resource outcome examples:

| Resource | transfer | sha256 | archive | restore | application |
| --- | --- | --- | --- | --- | --- |
| Database with application checks | passed | passed | passed | passed | passed |
| Database without application checks | passed | passed | passed | passed | not_tested |
| Database, restore test disabled | passed | passed | passed | not_tested | not_tested |
| `globals` | passed | passed | not_applicable | not_applicable | not_applicable |
| Directory | passed | passed / warning | passed / warning / failed / not_applicable / not_tested | not_applicable | not_applicable |

## 3. Job final states

| State | When | Published as snapshot? |
| --- | --- | --- |
| `COMPLETED` | all stages passed, no warnings, every file individually verified, restore tests passed (or there is no database in the source) | yes, `status = verified` |
| `COMPLETED_WITH_WARNINGS` | the commit succeeded but at least one of: a warning was recorded (optional resource failed, unstable files, archives corrupt at source, restore testing disabled, preflight warnings), restore test not passed, any file not individually verified | yes, `status = verified_with_warnings`; warnings are listed on the job and in the report |
| `QUARANTINED` | integrity failure: SHA-256 mismatch, missing/incomplete transfer, invalid database archive, restore test failure (including failed application checks), unstable files with `fail_on_unstable`, symlink escaping the directory | **no**; the work tree is moved to `quarantine/<source>/<job>/` |
| `FAILED` | could not complete: configuration, SSH auth or host key, missing required resource, storage problem, retries exhausted, command error | no |
| `CANCELLED` | cancelled by an operator | no |

Re-verification, restore-test, export and repository-check jobs that hit an integrity failure end `FAILED` (never `QUARANTINED`; nothing to move).

### Archive corrupt at the source

If a database dump is invalid (`pg_restore --list` fails) the job is quarantined: that is data Backup Center produced. If instead an archive that already **exists on the production server** (for example a broken `.tar.gz` in `existing-backups`) is corrupt, the copy is faithful (the checksums match), so the snapshot is kept but flagged: directory `archive = failed`, a job warning "N archive(s) on the SOURCE are corrupt", final state `COMPLETED_WITH_WARNINGS`, integrity status `warning`. The corruption is not silently reported as healthy, and it is not hidden by refusing the whole backup.

### Unstable files

A file is unstable when its size or modification time changed while the directory was listed, synced, hashed and listed again. After `max_unstable_retries` re-syncs, files still changing are copied but flagged: manifest entry `verified: false, unstable: true`, directory `sha256 = warning`, job warning, `COMPLETED_WITH_WARNINGS`. They are excluded from the source-versus-copy comparison, so their content is *not* proven to be a coherent point-in-time copy. Set `fail_on_unstable: true` to quarantine instead, or use a `write_freeze` / `filesystem_snapshot` hook for data that is written continuously. Databases do not have this problem: `pg_dump` gives each database a consistent snapshot.

## 4. The manifest, checksums and signature

Each snapshot carries:

| File | Content |
| --- | --- |
| `manifest.json` | schema version, job and source ids, `created_at`, config revision, consistency mode and guarantee text, storage mode, the list of files (`path`, `size_bytes`, `source_sha256`, `destination_sha256`, `verified`, `unstable`), the per-resource verification matrix, a summary (`transfer_complete`, `checksum_passed`, `archive_valid`, `restore_test_passed`, `restore_test_status`), warnings |
| `manifest.sig` | hex HMAC-SHA256 over the canonical JSON of the manifest with the key in `secrets/manifest_signing_key` |
| `checksums.sha256` | `sha256sum`-compatible list (`<sha256>  <path>`, paths relative to the snapshot root) |
| `verification.json`, `backup-report.json` | verification details, restore results, durations, warnings, notes (restic mode keeps the report beside the manifest in `verified/`) |

The signature detects accidental corruption and modification of manifests by anyone without the key. The key is on the same host, so it does not defend against an attacker who controls the Backup Center host. Verification by hand: [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#46-verify-the-manifest-signature).

The API reports `signature_valid` for each manifest (`GET /snapshots/{id}/manifest`); a missing manifest on storage returns 410, and a manifest without a valid signature reports `signature_valid: false`.

## 5. Re-verification jobs

| Job | UI / CLI | What it does |
| --- | --- | --- |
| Verify snapshot | Snapshots, "Verify" / `backup-center verify` | checks the manifest signature and recomputes SHA-256 and size of every file in the snapshot. For restic snapshots the entire snapshot is first restored into `recovery/.scratch/` (needs free space equal to the snapshot) and removed afterwards. Stores a `snapshot_sha256` verification record. |
| Restore test | Snapshots, "Restore test" or Recovery, mode "restore test" / `backup-center restore-test` | requires a valid signature, re-hashes each dump, then runs the level 4 and 5 restore test again. Records `last_restore_test_status` on the snapshot. |
| Repository check | Integrity, "Check repository" / `backup-center repository check` | see below |

## 6. Repository checks (restic mode)

| Level | Command | Reads | UI label |
| --- | --- | --- | --- |
| `metadata` | `restic check` | repository structure and index only; no pack data is read | "Metadata only: repository structure checked, data not read" |
| `sampled` | `restic check --read-data-subset=10%` | structure plus a 10 percent subset of pack data | "Sampled: only a subset of data was read" |
| `full` | `restic check --read-data` | structure plus all data | "Full: all data was read" |

Additionally, every check compares the snapshot rows in the metadata database with the repository: a snapshot missing from the repository fails the check (`snapshots_missing_from_repository`).

The scheduler runs a repository check automatically when the last check of that level (or, for the first one, the first snapshot) is older than: metadata 7 days, sampled 30 days, full 90 days. A fresh install is therefore not checked immediately. Trigger one on demand any time.

In `filesystem` mode there is no repository format to check; the only check is `full`: SHA-256 of every file of every snapshot against its signed manifest. The scheduler runs it every 90 days.

A failed check ends `FAILED`/`failed` with code `repository_corruption` and sends the `repository_corruption` notification. A check runs as an active job of the source: a long `full` check blocks a scheduled backup of that source until it ends.

The Integrity page shows, per source, the matrix for the newest verified job and the recent verification history with the depth of each check; the depth is always stated, never implied.

## 7. What to read after a backup

1. Job state: `COMPLETED` is the goal; read the warnings of `COMPLETED_WITH_WARNINGS`.
2. Integrity page: the matrix for each resource. Look for anything other than `passed`/`not_applicable`; understand every `not_tested`.
3. Snapshot page: "Consistency" text, restore test status, signature validity.
4. For a database you care about, add `required_tables`, `min_row_counts` and a query or two so level 5 is `passed` rather than `not_tested`.
5. Periodically run the manual full-recovery validation ([RESTORE_GUIDE.md](RESTORE_GUIDE.md#5-manual-full-recovery-validation)); no automatic check replaces it.

## Consistency and verification classes (snapshots)

Each snapshot records how consistent its generation was (`consistency_class`: `UNKNOWN`, `LIVE_FILE_COPY`, `CRASH_CONSISTENT`, `APPLICATION_NATIVE`, `APPLICATION_QUIESCED`) and how far it was verified (`verification_class`: `NOT_VERIFIED`, `CHECKSUM_VERIFIED`, `STRUCTURE_VERIFIED`, `RESTORE_VERIFIED`, `VERIFICATION_FAILED`). Snapshots created before migration 0008 stay `UNKNOWN` / `NOT_VERIFIED`; classic backups created afterwards are `LIVE_FILE_COPY` (best-effort mode) with `CHECKSUM_VERIFIED` or `RESTORE_VERIFIED`. A checksum never implies application consistency. Details for application backups: [APPLICATION_AWARE_BACKUP.md](APPLICATION_AWARE_BACKUP.md#4-consistency-and-trust-model).

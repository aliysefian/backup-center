# Restore guide

This guide covers recovering data from Backup Center snapshots when the application is working: browsing, the Recovery center (export and restore test), what a restore test does not prove, and a manual full-recovery validation. For recovery when Backup Center itself is gone, see [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md).

## 1. What a snapshot contains

Paths inside a snapshot (and in exports) are relative to the snapshot root:

```
databases/<dbname>.dump      pg_dump --format=custom, one per database
databases/globals.sql        pg_dumpall --globals-only (if backup_globals)
<directory-name>/...         the synced directory tree, e.g. media/..., existing-backups/...
```

Metadata (manifest, checksums, report) sits beside them; see [INTEGRITY_VERIFICATION.md](INTEGRITY_VERIFICATION.md#4-the-manifest-checksums-and-signature).

## 2. Browse and download (UI)

Snapshots, choose a snapshot: file tree (from the manifest index), SHA-256 per file, consistency text, restore-test status, manifest signature, comparison with another snapshot (added/removed/changed). Single-file download requires the `admin` role and is recorded in the audit log (`snapshot.download`); only files listed in the snapshot's manifest can be downloaded.

## 3. Recovery center (UI: Recovery)

The wizard steps: source, snapshot, scope (whole snapshot or selected databases/directories/paths), mode, validation, execute. Validation (`POST /recovery/validate`) checks that files match, that the recovery directory has at least 1.1 times the required free space, and that the mode is allowed.

| Mode | Role | What it does |
| --- | --- | --- |
| Export | admin | copies the selected files to `BACKUP_ROOT/recovery/<request-id>/`, verifies each copy against the SHA-256 in the manifest, and writes `RECOVERY-REPORT.json` there. For restic snapshots the selection is first restored (`restic restore --verify`) into `recovery/.scratch/`, then removed. |
| Restore test | operator | the level 4 and 5 restore test again for that snapshot ([INTEGRITY_VERIFICATION.md](INTEGRITY_VERIFICATION.md#5-re-verification-jobs)). Nothing is written to a production system and the temporary database is dropped. |
| Direct production restore | | disabled; see section 7 |

A restore-test request ends with status `completed` or `failed` and a report, like an export; the selected `resources` (for example `databases/bookdb.dump`) are honoured.

An export creates a job (`export`) that occupies the source until it finishes. Exports are created by the worker as `BC_UID`; mode `0700` on the request directory.

Fetch exported files on the host (as the owner of `BACKUP_ROOT`, or with sudo):

```bash
ls "$BACKUP_ROOT/recovery/"                        # one directory per request id
cat "$BACKUP_ROOT/recovery/<request-id>/RECOVERY-REPORT.json"
( cd "$BACKUP_ROOT/recovery/<request-id>" && ls -R | head )
```

Exports are never cleaned automatically. Delete them when done (they are plaintext copies of production data):

```bash
rm -rf "$BACKUP_ROOT/recovery/<request-id>"
```

## 4. Restoring from an export

### 4.1 A database into a scratch PostgreSQL

Use a PostgreSQL server of the **same or newer major version** than the one that produced the dump (`pg_restore` and the server must both be at least that version).

```bash
# throwaway server for inspection
docker run -d --name scratch-pg -e POSTGRES_PASSWORD=scratch -v "$BACKUP_ROOT/recovery/<request-id>/databases:/dumps:ro" postgres:17
docker exec scratch-pg createdb -U postgres bookdb_restored
docker exec scratch-pg pg_restore -U postgres --no-owner --exit-on-error -d bookdb_restored /dumps/bookdb.dump
docker exec scratch-pg psql -U postgres -d bookdb_restored -Atc 'select count(*) from books'
```

Extensions listed in the dump (`pg_restore --list FILE | grep EXTENSION`) must be installable on that server.

### 4.2 Files

Copy the exported tree back with `rsync -a` to a staging path on the target, compare with `checksums.sha256` (restic mode: from the snapshot's metadata), then move into place:

```bash
rsync -a --info=stats1 "$BACKUP_ROOT/recovery/<request-id>/media/" /restore/media/
```

Ownership and ACLs are not preserved by the backup (`--no-owner --no-group`); permissions and mtimes are. Reapply ownership on the target.

### 4.3 Into production

There is no tool for this by design. Whatever you do, first protect the current state: take a fresh `pg_dump` of the live database, stop the application, restore into a **new** database name, validate, and rename/switch (`ALTER DATABASE ... RENAME`, or point the application at the new name). Avoid restoring over a live database with `--clean`.

## 5. Manual full-recovery validation

The automatic restore test proves less than a real recovery. It does **not** validate:

* **Roles and ownership**: the restore uses `--no-owner`, so objects are owned by the restore user, and `globals.sql` is not loaded at all.
* **Privileges and default privileges**: `--no-privileges` skips `GRANT`/`REVOKE`.
* **Role passwords** (absent by default, `--no-role-passwords`).
* **Tablespaces, cluster configuration** (`postgresql.conf`, `pg_hba.conf`) and extensions' external dependencies.
* **Cross-database consistency** (`bookdb` versus `bookdb_new` are dumped sequentially).
* **Full application recovery**: the application's configuration, secrets, uploaded files not in a synced directory, cron/systemd units, reverse proxy, DNS, certificates.

Perform this drill at least quarterly and after changes to the schema, roles or deployment. Use a machine that is not production.

1. Export the latest snapshot (all resources) or restore it as in [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#4-recovering-without-backup-center).
2. Start a clean PostgreSQL of the production major version (same distribution/extensions as production if possible).
3. Restore globals first. Review the file; it creates the roles and tablespaces (tablespace directories must exist):

   ```bash
   psql -U postgres -v ON_ERROR_STOP=0 -f databases/globals.sql
   ```

   Roles are created without passwords by default; set them (`ALTER ROLE app_user PASSWORD '...'`) as production did.
4. Create each database with the original owner and restore **with** ownership and privileges (do not pass `--no-owner`/`--no-privileges`):

   ```bash
   createdb -U postgres -O app_owner bookdb
   pg_restore -U postgres --exit-on-error -d bookdb databases/bookdb.dump
   createdb -U postgres -O app_owner bookdb_new
   pg_restore -U postgres --exit-on-error -d bookdb_new databases/bookdb_new.dump
   ```

   Errors about missing roles mean the globals step is incomplete.
5. Compare with production: `\dt+`, `\du`, `\l`, `\dp`, sequence values, extension versions, row counts of key tables, `pg_dump --schema-only` diff against production's current schema.
6. Restore the file trees (media, existing backups) and compare file counts and sizes; spot-check a few files byte-for-byte against the manifest SHA-256.
7. Bring up a copy of the application against the restored database and files, using its real configuration (restore the application config and secrets from their own backups; Backup Center only backs up what you configured it to pull). Exercise the main user flows, including media that the database references.
8. Time the whole procedure; that number is your real RTO ([DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#8-rpo-and-rto)).
9. Record deviations and fix the source configuration (add checks, add directories, set `globals_role_passwords` deliberately).

## 6. Choosing a snapshot

Prefer the newest snapshot whose state is `COMPLETED` and whose restore test is `passed`. Snapshots with warnings are usable but read the warnings (unstable files, corrupt archives on the source). Remember that a snapshot reflects the production state at the time of the run; data written afterwards is not in it.

## 7. Direct production restore is disabled

The Recovery wizard shows "Direct production restore" as a disabled option. This is intentional:

* `BC_ALLOW_PRODUCTION_RESTORE` defaults to `false`: the API answers `403` ("direct production restore is disabled by configuration").
* Even if set to `true`, the API answers `501` ("direct production restore is intentionally not implemented; restore from an export using the runbook"). There is no code path that writes to a production server.
* Backup Center holds read-only credentials for production and the SSH account should be read-only; restoring is a manual, reviewed operation by design.

If you need to restore to production: export, validate on a scratch system (section 5), then perform the production change with your normal change process.


## Docker volumes and configuration

Docker artifacts are stored under `docker/` in the snapshot. Restore them manually; there is no automated restore test for volumes.

```bash
# recreate a named volume from docker/volume-<name>.tar
docker volume create <name>
docker run --rm --network none -v <name>:/v -v "$PWD/docker":/b:ro alpine tar -C /v -xf /b/volume-<name>.tar

# container configuration (image, env, mounts, ports) for reference when recreating containers
less docker/containers-inspect.json

# compose / env files (paths are relative to /)
tar -C / -xf docker/compose-files.tar
```

Bind-mounted directories are restored like any other directory resource (`bind-*`). Stop the containers before restoring into a volume.

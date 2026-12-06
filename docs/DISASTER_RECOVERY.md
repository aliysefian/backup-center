# Disaster recovery

This document answers: what do I need, and what do I do, when something big is gone? Most important is section 4: recovering your data with **no web UI and no original installation**, using only restic (or plain files), the repository password and standard PostgreSQL tools.

## 1. Scenarios

| Scenario | What is lost | Recovery |
| --- | --- | --- |
| Production server lost | production data | restore from the latest verified snapshot ([RESTORE_GUIDE.md](RESTORE_GUIDE.md)) |
| Backup Center containers/images lost | nothing persistent | `docker compose up -d --build`; data is under `BACKUP_ROOT` |
| Backup Center host lost, disk intact | host, containers | section 6 |
| Backup Center application broken or unavailable, data intact | UI/API | section 4 (no application needed) |
| `data/metadata.db` lost or corrupt | job history, audit, users, snapshot index | section 5 |
| Backup disk lost, offsite copy exists | local copies | restore the repositories from offsite, then section 6 |
| Backup disk lost, no offsite copy | everything on it | unrecoverable; see section 7 |
| restic password lost | all restic snapshots | unrecoverable (encryption) |

## 2. Secrets to escrow

Keep these outside the backup server, in at least two places (password manager, sealed envelope, separate vault). Test that you can read them back.

| Secret | Where | Why | If lost |
| --- | --- | --- | --- |
| restic repository password | `secrets/restic_password` | decrypts every repository (one password for all sources) | **backups unrecoverable** |
| manifest signing key | `secrets/manifest_signing_key` | verifies `manifest.sig` HMACs | data is still restorable; signatures can no longer be verified, and re-verification/restore-test jobs report an invalid signature |
| production SSH private key(s) | `secrets/sources/*` for YAML sources; `data/secrets/<source-id>/ssh_key` for UI sources | to continue pulling | generate a new key and install it on production |
| `known_hosts` for each source | `secrets/sources/known_hosts`, `data/secrets/<source-id>/known_hosts` | host identity pinning | re-verify fingerprints out of band and recreate |
| PostgreSQL password files | `secrets/sources/...`, `data/secrets/<source-id>/pg_password` | to continue dumping | reset the role password on production |
| `config/backup.yaml` | repo working copy | source definitions | re-enter sources in the UI |
| notification secrets | `data/secrets/_notify/` | SMTP/Telegram/webhook credentials | re-enter in Settings |
| `restore_db_password` | `secrets/restore_db_password` | protects the throwaway restore database | not critical; a new one can be generated (recreate `restore-db`) |

`init-storage.sh` generates a secret only if the file is missing or empty. **Never run it on a rebuilt host before restoring `secrets/restic_password`**: it would create a new, different password that cannot open your existing repositories.

The initial-admin file `data/initial_admin_password` is not a secret to keep.

## 3. Updating containers without losing backups

All persistent data is in host bind mounts (`BACKUP_ROOT/*`, `./secrets`, `./config`); containers are disposable. See [OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md#upgrading) for the procedure. Schema migrations are applied by the `init` service on every `docker compose up`.

## 4. Recovering without Backup Center

Needed on any Linux machine:

* the repository directory (a copy of `repositories/<source_id>`) or, in filesystem mode, the snapshot directory;
* the repository password (restic mode);
* restic (the same or a newer release than the one in the image, which is pinned in `backend/Dockerfile`), PostgreSQL server and client of at least the dump's major version, `sha256sum`, and `python3` or `openssl`;
* optionally the signing key to verify authenticity.

You do not need the metadata database, the containers, or the Backup Center source code.

### 4.1 Restic mode: find the snapshot

Repositories are at `$BACKUP_ROOT/repositories/<source_id>/`. Work from a copy or mount it read-only; use `--no-lock` for read-only media.

```bash
export RESTIC_REPOSITORY=/mnt/recovery/repositories/production-01
export RESTIC_PASSWORD_FILE=/safe/restic_password        # or: export RESTIC_PASSWORD=...
restic snapshots --no-lock
```

Columns: `Host` is the source id, `Tags` are `job:<job-id>` and `source:<source-id>`, `Paths` is the original work-tree path `/backups/staging/<source-id>/<job-id>`, `Time` is the job start time. Pick the newest, or the one you need:

```bash
SNAP=3f2a9c1e                                            # snapshot id (or: latest)
BASE=$(restic snapshots --no-lock --json "$SNAP" | python3 -c 'import json,sys; print(json.load(sys.stdin)[0]["paths"][0])')
echo "$BASE"                                             # /backups/staging/production-01/<job-id>
restic ls --no-lock "$SNAP" | head -50                   # see what is inside
```

Inside a snapshot: `databases/<db>.dump`, `databases/globals.sql`, one directory per synced tree, and `manifest.json`, `manifest.sig`, `checksums.sha256`, `verification.json` at the root.

### 4.2 Restore the files you need

```bash
mkdir -p /tmp/recovered
restic restore --no-lock "$SNAP" --target /tmp/recovered --verify \
  --include "$BASE/databases" \
  --include "$BASE/manifest.json" --include "$BASE/manifest.sig" --include "$BASE/checksums.sha256"
cd "/tmp/recovered$BASE"
ls -l databases
```

Add `--include "$BASE/media"` etc. for directory trees, or omit all `--include` options to restore the whole snapshot. `restore --verify` re-reads and checks what it wrote.

### 4.3 Filesystem mode

No restic. The snapshot is a directory:

```
$BACKUP_ROOT/verified/<source-id>/YYYY/MM/DD/HHMMSS-<job-id>/
    databases/ media/ existing-backups/ manifest.json manifest.sig checksums.sha256 backup-report.json
```

`cd` into it (or copy it first) and continue at 4.4.

### 4.4 Check the checksums

`checksums.sha256` lists `<sha256>  <relative-path>` for every file in the snapshot.

```bash
sha256sum -c checksums.sha256 --ignore-missing          # only the files you restored
sha256sum -c checksums.sha256 | grep -v ': OK$' || echo "all files OK"     # full restore
```

Any `FAILED` line means that file differs from what Backup Center verified at backup time.

### 4.5 Restore a database into a scratch PostgreSQL

Check which PostgreSQL produced the dump and what it needs:

```bash
pg_restore --list databases/bookdb.dump | head -15        # shows "Dumped from database version" and "Dumped by pg_dump version"
pg_restore --list databases/bookdb.dump | grep EXTENSION
```

Use a server and `pg_restore` of at least that major, with those extensions installed. For example with Docker:

```bash
docker run -d --name dr-pg -e POSTGRES_PASSWORD=dr -v "$PWD/databases:/dumps:ro" postgres:17
until docker exec dr-pg pg_isready -U postgres; do sleep 1; done
docker exec dr-pg createdb -U postgres bookdb
docker exec dr-pg pg_restore -U postgres --no-owner --exit-on-error -d bookdb /dumps/bookdb.dump
docker exec dr-pg psql -U postgres -d bookdb -Atc 'select count(*) from books'
```

or with a native installation:

```bash
createdb -U postgres bookdb
pg_restore -U postgres --no-owner --exit-on-error -d bookdb databases/bookdb.dump
```

For a faithful restore with owners and privileges, load `databases/globals.sql` first, create the database with the original owner and omit `--no-owner`; see [RESTORE_GUIDE.md](RESTORE_GUIDE.md#5-manual-full-recovery-validation). The same procedure restores `bookdb_new`.

Files are ordinary files in `media/` and `existing-backups/`; copy them back with `rsync -a`.

### 4.6 Verify the manifest signature

`manifest.sig` is `HMAC-SHA256(key, canonical_json(manifest))` in hex. The key is the content of `secrets/manifest_signing_key` with surrounding whitespace removed. The canonical JSON is `json.dumps(data, sort_keys=True, separators=(',',':'), ensure_ascii=False)` encoded as UTF-8 (this is `verification/manifest.py: canonical`; the stored `manifest.json` is pretty-printed, so it must be re-serialised).

Python:

```bash
python3 -I - /path/to/manifest_signing_key manifest.json manifest.sig <<'EOF'
import hashlib, hmac, json, sys
keyfile, mfile, sfile = sys.argv[1:4]
key = open(keyfile, "rb").read().strip()
data = json.load(open(mfile, encoding="utf-8"))
canon = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
good = hmac.new(key, canon, hashlib.sha256).hexdigest()
print("signature OK" if hmac.compare_digest(good, open(sfile).read().strip()) else "SIGNATURE MISMATCH")
EOF
```

openssl (JSON canonicalised by Python, HMAC by openssl):

```bash
PYTHONIOENCODING=utf-8 python3 -c 'import json,sys; sys.stdout.write(json.dumps(json.load(sys.stdin), sort_keys=True, separators=(",",":"), ensure_ascii=False))' < manifest.json \
  | openssl dgst -sha256 -hmac "$(cat /path/to/manifest_signing_key)" -r | cut -d' ' -f1
cat manifest.sig        # must be identical
```

Then confirm that the files match the manifest: each `files[].destination_sha256` equals the line in `checksums.sha256`. Files with `"verified": false` (unstable files) were copied but not proven coherent.

### 4.7 If the repository itself is damaged

```bash
restic check --no-lock                         # structure
restic check --read-data --no-lock             # reads all data (slow)
```

Restore from an offsite copy if available. restic can rebuild some metadata (`restic repair index`, `restic repair snapshots`), but read its documentation before running anything that writes to the repository, and do it on a copy.

## 5. The metadata database

`BACKUP_ROOT/data/metadata.db` is an SQLite database in WAL mode (with `-wal` and `-shm` files). **It is not part of any snapshot.** Contents: users and sessions, source definitions and their revisions, job history and logs, the snapshot index (`snapshots`, `snapshot_files`), verification history, audit log, notification settings and alert state.

### 5.1 Built-in encrypted backup (recommended)

Opt-in and off by default. Mount a directory that is **not** under `data/` (ideally another disk, or a path synced offsite) into the `scheduler` and `worker` containers and set:

| Variable | Default | Meaning |
| --- | --- | --- |
| `BC_METADATA_BACKUP_DIR` | unset (disabled) | where `metadata-<UTC time>.bcmeta` and a `.json` sidecar are written; refused when it is inside the data directory |
| `BC_METADATA_BACKUP_INTERVAL_HOURS` | `24` | the scheduler takes a new backup when the newest is older |
| `BC_METADATA_BACKUP_KEEP` | `14` | number of archives kept |
| `BC_METADATA_BACKUP_OFFSITE` | `false` | also upload the encrypted archives to every enabled offsite repository under `<prefix>/metadata-v1/<installation id>/`. A failed upload raises `metadata_backup_stale` |

Each backup uses the SQLite online backup API (safe while the stack runs), is checked with `PRAGMA integrity_check`, and is encrypted with AES-256-GCM using the **offsite key** (`offsite_key`), so that key's escrow ([section 2](#2-secrets-to-escrow)) is also what protects these backups. If the key is unreadable the feature does nothing and the alert `metadata_backup_stale` fires; the application itself is unaffected. The same alert fires when no backup is newer than twice the interval.

```bash
docker compose exec worker backup-center admin backup-metadata        # take one now
docker compose exec worker backup-center admin metadata-status        # age, key readable, count
docker compose exec worker backup-center admin restore-secrets --from /meta/secrets-20261206T031500Z.bcsec --to /app/recovery/secrets-restored
docker compose exec worker backup-center admin restore-metadata --from /meta/metadata-20261206T031500Z.bcmeta --to /app/recovery/metadata-restored.db
```

`restore-metadata` writes to a **new** path and never overwrites anything; it verifies the checksum from the sidecar and runs `integrity_check`. Swap the restored file in yourself (section 5.2). The sidecar lists the schema revision, row counts and the **names** (not contents) of the files in the secrets directory so a rebuild knows what to re-supply.

**Secrets archive.** Next to each database backup the scheduler writes `secrets-<time>.bcsec`: an encrypted tar of `data/secrets` (uploaded SSH keys, notification and offsite credentials; symlinks are skipped). `restore-secrets` extracts only plain files with safe names into a **new** directory with mode 0600. Still keep `restic_password`, `manifest_signing_key` and `offsite_key` in your own escrow: they are the keys that open everything else and cannot be stored inside an archive encrypted with one of them. `admin rebuild-index` can rebuild only the snapshot index from signed manifests: users, sources, schedules, jobs, alerts and the audit log come back only from a metadata backup.

### 5.1a Manual backup (alternative)

Never copy the file with `cp` while the stack runs (the WAL is not included). Use the SQLite online backup, from the host, as the user that owns `BACKUP_ROOT`, writing to a **different** disk:

```bash
#!/usr/bin/env bash
# /usr/local/sbin/bc-metadata-backup
set -euo pipefail
. /opt/backup-center/.env                       # provides BACKUP_ROOT
OUT=/mnt/other-disk/bc-meta                     # not on the BACKUP_ROOT disk
mkdir -p "$OUT"
DAY=$(date +%F)
sqlite3 "$BACKUP_ROOT/data/metadata.db" ".backup '$OUT/metadata-$DAY.db'"
test "$(sqlite3 "$OUT/metadata-$DAY.db" 'PRAGMA integrity_check;')" = ok
# uploaded keys and notification secrets (sensitive: encrypt or keep in a vault)
tar -C "$BACKUP_ROOT/data" -czf "$OUT/data-secrets-$DAY.tgz" secrets
chmod 600 "$OUT"/*
find "$OUT" -name 'metadata-*.db' -mtime +30 -delete
find "$OUT" -name 'data-secrets-*.tgz' -mtime +30 -delete
```

```
# crontab of the BACKUP_ROOT owner
30 4 * * * /usr/local/sbin/bc-metadata-backup >>/var/log/bc-metadata-backup.log 2>&1
```

Without the `sqlite3` CLI on the host you can use the container's Python and copy the result out:

```bash
docker compose exec -T worker python -c "import sqlite3; s=sqlite3.connect('/app/data/metadata.db'); d=sqlite3.connect('/app/data/metadata-backup.db'); s.backup(d); d.close()"
```

### 5.2 Restore it

```bash
docker compose stop api worker scheduler
cd "$BACKUP_ROOT/data"
mv metadata.db metadata.db.broken; rm -f metadata.db-wal metadata.db-shm
cp /mnt/other-disk/bc-meta/metadata-<date>.db metadata.db
chmod 600 metadata.db                           # must be owned by BC_UID
docker compose up -d                            # init runs migrations on the restored file
docker compose exec worker backup-center admin rebuild-index    # index snapshots published after that metadata backup
```

### 5.3 Without a backup: what can be rebuilt

| Item | Rebuildable? |
| --- | --- |
| Sources | yes: `config/backup.yaml` is re-imported by `init` on start; UI-created sources must be re-entered and their SSH keys/known_hosts/passwords re-uploaded (UI-uploaded secrets live in `data/secrets/`, which is lost if `data/` is lost) |
| First administrator | yes: a new `admin` and `initial_admin_password` are created when no users exist; other users are lost |
| Notification settings | no; re-enter |
| Job history, job logs, audit log, verification history | **lost** |
| Snapshot index (what the UI lists) | yes: `backup-center admin rebuild-index` (below) |
| Actual backups | not affected: repositories, `verified/` and quarantine are on disk |

Rebuild the snapshot index from disk with:

```bash
docker compose exec worker backup-center admin rebuild-index
```

It scans `verified/<source>/YYYY/MM/DD/HHMMSS-<job-id>/manifest.json`, imports a `snapshots` row and the `snapshot_files` rows for every manifest whose HMAC signature verifies (this needs `secrets/manifest_signing_key`; for restic snapshots it also reads `snapshot.json`), and prints a JSON summary (`manifests_found`, `imported`, `already_indexed`, `rejected`). Manifests with a missing or invalid signature are rejected and listed, and the exit code is 1 if any were rejected. The command is idempotent (a job id that is already indexed is skipped). Rebuilt snapshots get status `verified` (or `verified_with_warnings` if the manifest recorded warnings); the pinned flag is not restored. Run it after restoring a metadata backup too, to pick up snapshots published since that backup. Source definitions must exist first (re-import the YAML or recreate the sources) for the UI to show the snapshots under a source.

Job history, logs, audit log, users, notification settings and verification history cannot be rebuilt. Retention manages rebuilt snapshots again as usual.

## 6. Rebuilding Backup Center on a new host

1. Install Docker and Compose; obtain the same Backup Center version (or newer) and your `.env` and `config/`.
2. Provide the disk contents: mount the disk at `BACKUP_ROOT`, or copy `repositories/`, `verified/` (and optionally `quarantine/`) from offsite, keeping ownership at `BC_UID`.
3. **Restore `./secrets/` from escrow before anything else**: `restic_password`, `manifest_signing_key`, `sources/`. Then run `./infrastructure/scripts/init-storage.sh` (it will not overwrite existing secrets or data; it creates missing directories and markers).
4. Restore `data/metadata.db` (5.2) and `data/secrets/`, or start without them (5.3). Afterwards run `docker compose exec worker backup-center admin rebuild-index` to (re)index the snapshots found under `verified/`.
5. Check that the production SSH accounts still allow this host (a `from="..."` restriction in `authorized_keys` must include the new address).
6. `docker compose up -d --build`, then `docker compose exec worker backup-center preflight`, `... verify --latest`, `... repository check --level metadata`, and one manual `run`.

## 7. Offsite copies

Backup Center supports optional S3 offsite replication with independent encrypted recovery points. It is disabled until an administrator configures a repository and assignments. Follow [OFFSITE_STORAGE.md](OFFSITE_STORAGE.md) for cloud-only recovery. For deployments that have not enabled S3, copy at least `repositories/` (restic mode) or `verified/` (filesystem mode), the metadata backups of 5.1 and the escrowed secrets, to another site.

Options:

* `restic copy` into a second repository (encrypted, deduplicated, can have its own password; use a remote with append-only mode to resist ransomware):

  ```bash
  restic -r sftp:backup@offsite:/srv/restic/production-01 --password-file /safe/offsite_password \
    copy --from-repo /srv/backup-center/repositories/production-01 --from-password-file /safe/restic_password
  ```

* File-level sync of `repositories/<source>` (for example `rclone sync` or `rsync -aH`). Restic packs are write-once; copying while no backup, retention or prune is running for that source gives a consistent copy. A copy taken mid-prune may be inconsistent: run `restic check` on the copy.
* Filesystem mode: `rsync -aH --delete-after verified/ offsite:/...` preserves hard links.

If using the manual options above, run these from the host (cron or systemd timer) with their own credentials. Monitor them: see [OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md#monitoring).

Ransomware or operator error on the backup host can delete local backups. Cloud immutability is only claimed when versioning and provider Object Lock retention on actual objects are verified; ordinary cloud copies have no guaranteed immutability.

## 8. RPO and RTO

* **RPO** (how much data you can lose) is bounded by the age of the newest **verified** snapshot at the moment of the disaster, not by the schedule alone. With one daily run it is up to 24 hours plus the duration of the run, and longer after any failed or skipped run. The `missing_backup` alert fires when the newest snapshot is older than `BC_FRESHNESS_HOURS` (30 h default) and the Overview shows `at_risk`.
* **RTO** (how long to be running again) is dominated by retrieving data, `pg_restore`, copying files, and bringing the application up; the backup system's part is usually the smaller share.

Worked example (all numbers are assumptions; measure yours in a drill):

| Item | Value |
| --- | --- |
| Schedule | 03:00 daily; run takes 1 h 40 min |
| Newest snapshot | started 03:00 on day D, published 04:40 |
| Disaster | 02:30 on day D+1 (before the next run) |
| Data lost (RPO achieved) | from about 03:00 on day D to 02:30 on D+1, roughly 23.5 h; if the day D+1 run had failed and the disaster hit at 20:00, about 41 h |
| Data size | `bookdb` dump 8 GB (restored size 40 GB), media 200 GB |
| Detect and decide | 30 min |
| Repository on intact local disk | 0 min to retrieve; from offsite at 100 MB/s: about 50 min for 300 GB |
| `restic restore` media | 200 GB at 100 MB/s, about 35 min (in parallel with the database) |
| `pg_restore` of bookdb | about 45 min (the restore test's `restore_duration_s` in the job's `verification.json` is a lower-bound hint: that server runs with `fsync=off`) |
| Globals, validation, application start-up | 50 min |
| **RTO** | 30 + 45 + 50 = 125 min, about 2 h with intact local storage (database and media restores run in parallel); about 3 h if the repository must first come from offsite (+50 min) |

To improve RPO: schedule more often only if the source tolerates the load (one schedule per source is supported; run additional manual or CLI backups), and keep an eye on failed runs. To improve RTO: rehearse, pre-provision a standby PostgreSQL, keep the repository on fast storage.

## 9. Known consistency limitations

* Databases are dumped **sequentially**. Each database dump is internally consistent, but `bookdb` and `bookdb_new` are not consistent with each other. Only a `write_freeze` hook (administrator-defined, trusted, not verified) gives cross-database consistency.
* Directory copies are **best effort live copies**. Files that change during the transfer are detected (size/mtime differ between listings), retried, then flagged as unstable and not reported as verified.
* A database and its directories (for example `bookdb` and `media`) are captured at different moments. A row may reference a file that was uploaded later, or vice versa. The `media_references` check detects missing files only up to the sampled rows and tolerates the ratio you configure.
* Hooks (`write_freeze`, `filesystem_snapshot`) are executed on trust. The report records that they ran, not that they worked. Writes are unfrozen right after the data was captured; a failing unfreeze hook raises a job warning that must not be ignored.
* A snapshot is a point-in-time copy of what the SSH user could read. Anything not in a configured database or directory (application code, configuration, secrets, other databases, cron, certificates) is not backed up.
* The restore test proves loadability, not roles, privileges, or application behaviour ([RESTORE_GUIDE.md](RESTORE_GUIDE.md#5-manual-full-recovery-validation)).
## Offsite-only recovery

When both the production server and the Backup Center host are lost, recover the offsite encryption key and original repository ID from independent escrow. A fresh Backup Center installation can configure the old repository ID, discover signed cloud completion markers, import its remote catalog, and stream verified artifacts into an isolated recovery area. Follow the detailed sequence and limitations in [OFFSITE_STORAGE.md](OFFSITE_STORAGE.md#cloud-only-disaster-recovery). Do not rely on cloud recovery until a full rehearsal with actual provider credentials succeeds.

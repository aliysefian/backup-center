# Troubleshooting

Format: symptom, cause, fix. Commands assume the working directory is the Backup Center checkout and `BACKUP_ROOT` is set (`set -a; . ./.env; set +a`).

## How to read job events and logs

| Where | What |
| --- | --- |
| UI: Backup Jobs, job page | state timeline, per-resource matrix, live log (SSE), error box with `code` and message |
| CLI: `docker compose exec worker backup-center jobs show <job-id>` | JSON with `state`, `error` (`code`, `message`, `transient`), `warnings`, `result`, `stage_durations` |
| CLI: `... jobs list --state FAILED --limit 20` | find the job |
| API: `GET /api/v1/jobs/<id>/logs?level=ERROR,WARNING&limit=500` | persisted log events (`q=` substring filter, `after_id=` cursor) |
| `docker compose logs --since 1h worker scheduler api` | JSON lines: `ts`, `level`, `logger`, `msg`, `correlation_id`, `exc` |
| `docker compose logs init` | migrations, storage check, seeded sources, admin creation |
| `backup-center preflight [--source ID]` | the same checks a job starts with, without running a job |

Job `error.code` values you will meet: `ssh_hostkey`, `ssh_auth`, `unreachable` (transient network), `preflight_local`, `preflight_source`, `pg_version`, `command_failed`, `storage`, `checksum_mismatch`, `archive_invalid`, `restore_failed`, `unstable_files`, `interrupted`, `repo_commit`, `tampered`, `internal`.

## GitLab / application-aware backups

Error codes (`remote_backup_active`, `gitlab_backup_failed`, `remote_state_unknown`, `hook_failed`, `archive_invalid`, ...) and their fixes are listed in [APPLICATION_AWARE_BACKUP.md](APPLICATION_AWARE_BACKUP.md#12-troubleshooting).

## SSH: host key verification failed (`ssh_hostkey`)

* **Symptom**: job `FAILED`, code `ssh_hostkey`, message `Host key verification failed` or `REMOTE HOST IDENTIFICATION HAS CHANGED` / `no matching host key`. Not retried.
* **Causes**: the server's host key changed (reinstall, new key), you connect to a different address/port than the `known_hosts` line (`host` vs `[host]:port`), the file lacks a key type the server offers, or someone is intercepting the connection.
* **Fix**: verify the current fingerprint out of band ([SSH_SETUP.md](SSH_SETUP.md#5-host-key-trust-known_hosts)), then replace the `known_hosts` file/entry. Test: `docker compose exec worker backup-center preflight --source <id>`. Never disable checking (it cannot be disabled).

## Permission denied (publickey) (`ssh_auth`)

* **Symptom**: job `FAILED`, code `ssh_auth`, `Permission denied (publickey)`. Not retried.
* **Causes** and checks on the production host:
  * wrong key or wrong user: compare `ssh-keygen -y -f secrets/sources/<key>` with the line in `authorized_keys`;
  * permissions: home not writable by others, `~/.ssh` 700, `authorized_keys` 600, all owned by the user;
  * the account is locked with `passwd -l` and `UsePAM yes` (use `usermod -p '*'`), or not in `AllowUsers`;
  * `from="..."` does not include the backup server's address (look in the production `auth.log`/journal for the source address);
  * the private key file is unreadable by `BC_UID` or has loose permissions (`UNPROTECTED PRIVATE KEY FILE`);
  * the key is passphrase-protected (unsupported).
* **Fix**: correct the above; debug with `sshd -d` on an alternate port, or the raw ssh command in [SSH_SETUP.md](SSH_SETUP.md#6-test-the-connection).

## Production server unreachable (transient)

* **Symptom**: job in `RETRYING` with backoff (`1m, 2m, 4m` with jitter), then `FAILED` after `BACKUP_RETRY_ATTEMPTS` retries; notification `source_unreachable`.
* **Cause**: network/firewall, sshd down, DNS, `connect_timeout` too low.
* **Fix**: check connectivity from the worker: `docker compose exec worker ssh -o BatchMode=yes ... true` (SSH_SETUP). Note the worker is on the `egress` network; Docker DNS and host firewall rules apply.

## Storage marker missing

* **Symptom**: job `FAILED` code `storage` / `preflight_local`: `storage: verified: marker .backup-center-marker missing in /backups/verified (storage not initialised, or the host mount is not available)`; `readiness` returns 503; `init` exits non-zero with `storage not ready: ... Run ./infrastructure/scripts/init-storage.sh on the host`. Containers never create markers.
* **Cause**: the disk is not mounted at `BACKUP_ROOT`, a different directory is mounted, or `init-storage.sh` was never run for this location.
* **Fix**: `mountpoint "$BACKUP_ROOT"`; mount the disk; `ls "$BACKUP_ROOT"/*/.backup-center-marker`; then `docker compose up -d` (re-runs `init`). If the data really is gone and you have deliberately started fresh, run `./infrastructure/scripts/init-storage.sh`. Do not copy marker files around to silence the error. See [STORAGE_CONFIGURATION.md](STORAGE_CONFIGURATION.md#3-the-backup-center-marker-fail-safe).
* Related: `staging and verified directories are on different filesystems` means the two directories are on different mounts; they must share one filesystem.

## Insufficient free space

* **Symptom**: `insufficient free space: <free> bytes free, need >= <needed>`; job fails in `PREFLIGHT` before writing; `low_storage` notification.
* **Cause**: free space below `max(5 GiB, 5 percent of the filesystem)` plus 1.25 times the previous snapshot size.
* Low free space only blocks backup jobs (preflight) and raises alerts; it does not stop `init` or fail `/readiness`.
* **Fix**: free space: [OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md#disk-full): purge `quarantine/`, delete old exports in `recovery/`, apply retention, enlarge the disk. Existing backups are not touched by the failed job.

## Restore test: extension missing on restore-db

* **Symptom**: job `QUARANTINED`, code `restore_failed`: `required extensions not available on restore server: ['postgis']`.
* **Cause**: the stock `postgres` image of `restore-db` lacks the extension used by the dump.
* **Fix**: set `RESTORE_DB_EXTRA_PACKAGES` in `.env` ([PRODUCTION_SETUP.md](PRODUCTION_SETUP.md#restore-db-extensions)), `docker compose up -d --build restore-db`, then re-run the backup or `restore-test --latest`.

## Restore test: other failures

| Message | Cause | Fix |
| --- | --- | --- |
| `restore server (PG 16) is older than the source (PG 17)` | `RESTORE_PG_MAJOR` lower than the dumped server | raise `RESTORE_PG_MAJOR` in `.env`, `docker compose up -d --build restore-db` |
| `pg_restore failed ... No space left on device` | restore-db tmpfs too small | raise `RESTORE_DB_TMPFS` (and `RESTORE_DB_MEM_LIMIT`) |
| `pg_restore exceeded 3600s` | huge database | set `BC_RESTORE_TIMEOUT_SECONDS` |
| `validation failed: table public.x (...)`, `row count ... >= N`, `query ... (...)` | your application checks failed on the restored data | the backup really lacks what you expect, or the check is wrong; the job is quarantined, inspect `jobs show` and `verification.json` |
| `restore-db reachable: OperationalError ...` | restore-db unhealthy or secret mismatch | `docker compose ps restore-db`, `docker compose logs restore-db`. If you regenerated `secrets/restore_db_password` after the container's data existed, recreate it: `docker compose up -d --force-recreate restore-db` (its data is ephemeral) |

## pg_dump older than the server (`pg_version`)

* **Symptom**: `remote pg_dump (pg_dump (PostgreSQL) 14.x) is older than the server (PG 16); install a compatible client`; job `FAILED`, not retried.
* **Cause**: the first `pg_dump` on the SSH user's `PATH` is older than the server (common on Debian with a distribution `postgresql-client`).
* **Fix**: install `postgresql-client-16` from PGDG on the production host and put it first on the SSH user's non-interactive `PATH`, or use `mode: docker` / `tunnel`. See [POSTGRESQL_SETUP.md](POSTGRESQL_SETUP.md#2-pg_dump-version-rules). If the server is newer than PostgreSQL 17 the stock backup-server tools cannot verify the dump either.

## Other PostgreSQL errors

| Message | Cause | Fix |
| --- | --- | --- |
| `FATAL: password authentication failed for user "backup_user"` | wrong password file or `pg_hba.conf` | test with `psql` on the production host (POSTGRESQL_SETUP section 7) |
| `FATAL: no pg_hba.conf entry` | no entry for 127.0.0.1 and that role/database | add the entries, reload |
| `permission denied for table/schema` | role lacks `pg_read_all_data` | `GRANT pg_read_all_data TO backup_user;` |
| `dump of <db> is empty` | dump produced no output | check disk space in `remote_tmp_dir`, run the dump by hand |
| `ssh tunnel failed` | forwarding forbidden by the key/`sshd_config` | allow `permitopen` or use host mode |
| globals warning in a job | `pg_dumpall --globals-only` failed | check role permissions; `globals_role_passwords: true` needs a superuser |

## Job stuck, `INTERRUPTED`, lease recovery

* **Symptom**: a job shows a running state but the log has not advanced for minutes; or the history shows `INTERRUPTED` then `QUEUED`.
* **Meaning**: workers extend a lease every 15 s (lease length 90 s). If the worker dies (crash, `docker kill`, host reboot) the lease expires; `recover_stale` (run by every worker loop and every scheduler tick) marks the job `INTERRUPTED` and re-queues it, or fails it (`interrupted`) when `attempt > BACKUP_RETRY_ATTEMPTS`. The resumed run reuses the staging mirror.
* **Checks**:

  ```bash
  docker compose ps
  docker compose exec worker backup-center healthcheck worker
  docker compose exec worker backup-center status      # heartbeat ages
  docker compose logs --since 30m worker
  ```

* **If the worker is alive but the job is simply long** (large dump, hashing): the progress events keep arriving; wait, or cancel it (Backup Jobs, Cancel; `POST /jobs/<id>/cancel`). Cancel takes effect at the next checkpoint (within about a second during subprocesses, which are killed).
* **Queued but never starts**: no worker running, or `MAX_PARALLEL_JOBS` reached, or the job is `RETRYING` with a future `available_at`.
* **`a job is already active for this source` (HTTP 409, CLI exit 4)**: exactly one non-connection-test job may be active per source; look at Backup Jobs for the active one (it may be a repository check or retention job).

## `database is locked`

* **Symptom**: errors mentioning `database is locked` in api/worker/scheduler logs.
* **Cause**: another process holds the SQLite write lock longer than the 30 s busy timeout: an interactive `sqlite3` session with an open transaction, a backup tool that copied the file non-atomically, or `data/` on NFS/SMB or another filesystem with broken locking.
* **Fix**: close the interactive session; keep `BACKUP_ROOT` on a local filesystem; take copies only with `sqlite3 ... ".backup"` ([DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#51-back-it-up)); never delete `metadata.db-wal` while services run. Check with `fuser -v "$BACKUP_ROOT/data/metadata.db"*`.

## rsync exit codes

Seen in job errors as `rsync failed (exit N)`. rsync is run over the same restricted SSH options as everything else.

| Exit | Meaning | Backup Center behaviour | Typical fix |
| --- | --- | --- | --- |
| 0 | success | continue | |
| 11 | error in file I/O | permanent failure | check local disk (full? permissions on `staging`) |
| 12 | error in rsync protocol data stream | transient, retried | network or remote rsync problem |
| 23 | partial transfer due to error (often unreadable files) | permanent failure for required directories; warning and skipped for `required: false` | fix permissions on the production host ([SSH_SETUP.md](SSH_SETUP.md#2-create-the-account)) or add `excludes` |
| 24 | source files vanished during transfer | tolerated; the stability check handles it | none; consider a freeze/snapshot hook |
| 30 | timeout in data send/receive | transient, retried | raise `timeout_seconds`, check the network |
| 10, 35 | socket I/O error / timeout waiting for daemon | transient, retried | network |
| 255 | ssh connection failure | transient; host-key/auth failures are classified separately | see the SSH sections above |

Also: `remote directory <path> does not exist or is unreadable` (listing step) means a wrong `remote_path` or permissions on a parent directory.

## Quarantine inspection

* **Symptom**: job `QUARANTINED`, notification `checksum_mismatch` / `restore_failed`.
* **Where**: `$BACKUP_ROOT/quarantine/<source-id>/<job-id>/` with `FAILURE.json`:

  ```bash
  sudo cat "$BACKUP_ROOT/quarantine/<source>/<job>/FAILURE.json"
  docker compose exec worker backup-center jobs show <job-id>
  ls -la "$BACKUP_ROOT/quarantine/<source>/<job>/databases"
  docker compose exec worker sha256sum /backups/quarantine/<source>/<job>/databases/*.dump
  ```

* **Common causes**: `checksum_mismatch` (data changed or corrupted between source and backup: flaky disk, memory, network; or files still being written), `archive_invalid` (dump unreadable), `restore_failed` (extension, version, or your application checks failed), `unstable_files` (only with `fail_on_unstable`).
* **Action**: read the message; re-run the backup; if `checksum_mismatch` repeats, test the disk and RAM of the backup host. A directory mirror that failed checksums is repaired automatically: the next sync compares by content (`--checksum`).
* **Cleanup**: nothing removes quarantined data; delete after diagnosis ([STORAGE_CONFIGURATION.md](STORAGE_CONFIGURATION.md#8-quarantine)).

## Backup ends `COMPLETED_WITH_WARNINGS`

Open the job: the warnings list names the cause. Frequent ones:

| Warning | Meaning / action |
| --- | --- |
| `N file(s) kept changing during transfer and are NOT verified` | unstable files; use a hook, `fail_on_unstable`, or exclude churning paths |
| `N archive(s) on the SOURCE are corrupt` | broken archive already present on production; fix it there |
| (no warning) archives of an unsupported format, including plain `.sql` | not a job warning any more: the directory's `archive` status is `not_tested` or `warning` and the files are listed in the resource details |
| `database restore testing is disabled` | `RESTORE_TEST_ENABLED=false` or `database_restore_test: false` |
| `optional resource ... failed` | a `required: false` database/directory failed |
| `preflight ...` | non-blocking preflight warning (optional directory missing) |

## Sign-in problems

| Symptom | Cause | Fix |
| --- | --- | --- |
| Login "works" but returns to the login page | `COOKIE_SECURE=true` while using plain HTTP | use HTTPS, or set `COOKIE_SECURE=false` and `docker compose up -d` |
| 429 too many failed attempts | 5 failures in 15 minutes for that address or user | wait 15 minutes; if behind a proxy all users share one address |
| 403 `password change required` | `must_change_password` | change the password first |
| 403 `CSRF token missing or invalid` | API client without `X-CSRF-Token` | send the token returned by login/`me` |
| `initial_admin_password` missing | users already exist, or `init` failed | `docker compose logs init`; create another admin with `backup-center admin create-user` |

## Notifications not arriving

* Settings, Notifications: the event must be enabled (`backup_success` is off by default), a provider enabled, the test message delivered. Provider failures are only written to the logs (`notification via <provider> failed`): `docker compose logs scheduler worker api | grep notification`.
* De-duplication: the same event+source is suppressed for 360 minutes (`dedup_window_minutes`) while active; it re-arms after a success resolves it, or with `backup-center admin clear-alerts`. With no provider enabled alerts are recorded but no window starts.
* Email uses SMTP with optional STARTTLS (plain connection upgraded with STARTTLS; implicit TLS on port 465 is not supported).
* A source with an enabled schedule that never produced a snapshot raises `missing_backup` once it is older than `BC_FRESHNESS_HOURS`.

## Demo environment

* **Clearing a demo fault**: faults are one-shot files; remove an unused one with `rm -f "$BACKUP_ROOT/data/demo_fault"`. A fault is consumed by the first job that reaches the corresponding stage; the following backup is normal. The `corrupt_dump`/`corrupt_media` faults leave the mirror corrupted until the next sync, which repairs it by checksum.
* **Reset the demo**: `docker compose -f docker-compose.yml -f docker-compose.demo.yml down` or `make demo-reset` (asks first, then deletes the data under `BACKUP_ROOT`); `demo-prod`'s data is tmpfs and re-seeded on rebuild.
* Host-key errors after rebuilding `demo-prod`: re-run `./infrastructure/demo/setup-demo.sh` only if the secrets are missing; it does not regenerate existing keys.

## Staging growing / disk filling

`staging/<source>/_mirror` is permanent (one copy of each synced directory). Job trees of failed jobs are kept for 7 days for diagnosis and then removed (cancelled jobs remove theirs at once). `quarantine/` and `recovery/` are never cleaned automatically. See [OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md#disk-full).

## Read-only Backup Export

See the table in [READ_ONLY_EXPORT.md](READ_ONLY_EXPORT.md#15-troubleshooting): unreachable server (unknown, not failed), host key mismatch, rejected manifests, expired exports, storage pressure on the server and `backup-export doctor` failures.

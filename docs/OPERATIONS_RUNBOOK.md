# Operations runbook

Routine procedures for running Backup Center. Commands assume the checkout is the working directory and `BACKUP_ROOT` is loaded (`set -a; . ./.env; set +a`). CLI commands run in the worker container: `docker compose exec worker backup-center ...`.

## Daily checks (5 minutes)

1. **Overview page**: every source should be `protected` (fresh snapshot and passed restore test). `unproven` means fresh but restore test not passed; `at_risk` means stale or failing; `unprotected` means no snapshot. The alerts list should be empty (it also reports missing worker/scheduler heartbeats older than 2 minutes).
2. **Failures**: `docker compose exec worker backup-center jobs list --state FAILED --limit 5` and `--state QUARANTINED`. Open anything new ([TROUBLESHOOTING.md](TROUBLESHOOTING.md)).
3. **Containers**: `docker compose ps` (api, worker, scheduler, frontend, restore-db healthy; `init` exited 0).
4. **Storage**: `df -h "$BACKUP_ROOT"`; `curl -s localhost:8080/api/v1/readiness`.
5. Your external freshness check ([Monitoring](#monitoring)) is green.

## Weekly

* Integrity page: read the matrix of each source; make sure nothing is silently `not_tested`; check the repository check history (metadata checks run automatically every 7 days).
* Review job warnings (`COMPLETED_WITH_WARNINGS`) and quarantine: `ls "$BACKUP_ROOT"/quarantine/*/` ; purge what has been analysed.
* `ls "$BACKUP_ROOT"/recovery/` and delete old exports.
* Activity, Audit log: unexpected logins, source changes, downloads.
* Container logs: `docker compose logs --since 7d api worker scheduler | grep -E '"level": "(ERROR|CRITICAL)"'` (JSON lines).
* Review pending updates ([Upgrading](#upgrading)).

## Monthly

* **Restore drill**: perform the manual full-recovery validation from the latest snapshot on a separate machine ([RESTORE_GUIDE.md](RESTORE_GUIDE.md#5-manual-full-recovery-validation)), and once per quarter the no-application recovery ([DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#4-recovering-without-backup-center)). Record the time taken.
* Run a deeper repository check off-hours: `backup-center repository check --level sampled` (or `full`; the scheduler runs sampled every 30 days and full every 90 days). Remember that it occupies the source: a scheduled backup that falls due meanwhile is deferred (retried every scheduler tick) until it ends, up to the 6 h misfire grace.
* Retention dry run to see what would go ([Retention](#retention)).
* Confirm the escrowed secrets are readable and match (`sha256sum secrets/restic_password` against the escrow copy).
* Confirm the `metadata.db` backups and offsite copies are current and restore.
* Send a test notification; review user accounts and roles.

## Adding a source

1. Prepare the production side: SSH account and restrictions ([SSH_SETUP.md](SSH_SETUP.md)), PostgreSQL role ([POSTGRESQL_SETUP.md](POSTGRESQL_SETUP.md)).
2. Create it:
   * UI (admin): Sources, Add source. Steps: Server Connection (host, user, private key, host key discovery with out-of-band confirmation), Databases, Remote Directories, Schedule, Storage & Verification (verification, retention, consistency), Review & Test.
   * or YAML: add a block to `config/backup.yaml`, put keys into `secrets/sources/`, then `docker compose exec worker backup-center config validate` and `config import` (new ids only).
3. `docker compose exec worker backup-center preflight --source <id>` (or "Test connection" in the UI).
4. First run now: `docker compose exec worker backup-center run --source <id>`. A new source does not run until its next scheduled time otherwise.
5. Read the result on the Integrity page; add application checks (`required_tables`, `min_row_counts`, `queries`) so level 5 is `passed`.
6. Check the next scheduled time on Settings, Schedules.
7. **Setup check** (Sources, the clipboard icon): run the coverage preview. It lists every configured directory read-only (`rsync --list-only`) and shows files, bytes, the top-level entries, **how many files your excludes hide**, database reachability and whether the restore server is older than the source's PostgreSQL. It reports a wrong or unreadable path, excludes that remove everything, and directory expectations that would already fail. When it finishes without errors, press *confirm coverage*: this records that an operator reviewed what is captured for the current configuration revision (any later edit asks again). The same dialog lists open items such as no offsite repository assigned or never tested. These are advisory by default: they never stop a backup. Set `BC_REQUIRE_SETUP_FOR_PROTECTED=true` to make *coverage confirmed*, *no preview errors* and *every assigned offsite repository tested* a condition for the **protected** status (a source missing one shows **unproven**). It is off by default so upgrading never changes the status of existing sources; having no offsite repository at all never blocks.

Editing an existing source (UI, admin) creates a new revision; running jobs keep the revision they started with. For YAML-managed sources edit the file and run `config import --overwrite` (this overwrites the stored configuration of every source in that file, including changes made in the UI). A source with jobs or snapshots cannot be deleted, only disabled.

## Rotating SSH keys

See [SSH_SETUP.md](SSH_SETUP.md#7-rotating-the-ssh-key). In short: add the new public key next to the old one, switch the source to the new private key, run `preflight` and a backup, then remove the old public key.

## Rotating the restic password

All repositories share `secrets/restic_password`. Rotation adds a new restic key, switches the secret, and removes the old key. It does **not** re-encrypt data: restic's master key is unchanged, so a copy of the repository obtained earlier together with the old password stays readable. (To change the master key you must create a new repository and copy snapshots into it with `restic copy`.)

```bash
# 0. quiesce: no running job; stop the services that use the repositories
docker compose exec worker backup-center status
docker compose stop scheduler worker api

R() {  # run restic against one repository inside a one-off worker container
  docker compose run --rm --no-deps -T \
    -e RESTIC_REPOSITORY="/backups/repositories/$1" \
    -e RESTIC_PASSWORD_FILE=/run/secrets/restic_password \
    -e RESTIC_CACHE_DIR=/app/data/restic-cache \
    worker restic "${@:2}"
}

# 1. new password into the data dir (visible in the container as /app/data)
head -c 48 /dev/urandom | base64 | tr -d '\n=+/' | head -c 48 > "$BACKUP_ROOT/data/restic_password.new"
chmod 600 "$BACKUP_ROOT/data/restic_password.new"

# 2. add the new key to every repository; note the id of the current (old) key (marked with *)
for r in "$BACKUP_ROOT"/repositories/*/; do
  n=$(basename "$r"); echo "== $n"
  R "$n" key add --new-password-file /app/data/restic_password.new
  R "$n" key list
done

# 3. switch the secret (keep the old one until step 5 is done)
cp -p secrets/restic_password secrets/restic_password.old
cp "$BACKUP_ROOT/data/restic_password.new" secrets/restic_password
chmod 600 secrets/restic_password

# 4. remove the old key id (from the key list above) from every repository, authenticating with the new password
R <source-id> key remove <OLD-KEY-ID>
R <source-id> key list          # exactly the new key remains

# 5. restart everything, verify, then securely delete leftovers
docker compose up -d --force-recreate
docker compose exec worker backup-center repository check --level metadata
shred -u secrets/restic_password.old "$BACKUP_ROOT/data/restic_password.new"
```

Escrow the new password immediately and replace the old escrow copy. Offsite repositories created with `restic copy` have their own passwords and are rotated separately.

## Upgrading

Persistent data is on bind mounts, so rebuilding containers never touches backups.

```bash
# 1. be sure nothing important is running (a running job would be checkpointed and re-queued, but avoid it)
docker compose exec worker backup-center status
# 2. fresh copy of the metadata database (DISASTER_RECOVERY.md section 5.1)
/usr/local/sbin/bc-metadata-backup
# 3. update the checkout (git pull or replace files), review the changes to docker-compose.yml and .env.example
# 4. rebuild and restart
docker compose up -d --build
# 5. check
docker compose logs init | tail
docker compose ps
docker compose exec worker backup-center preflight --local-only
docker compose exec worker backup-center verify --latest
```

What happens: `docker compose up -d --build` rebuilds the image, recreates changed containers, and re-runs the `init` service, which applies Alembic migrations to `metadata.db`, ensures directories and markers, and (only if no user exists) provisions the admin. The worker has `stop_grace_period: 120s`: a running job reaches a checkpoint and is re-queued and resumed by the new worker. Alembic migrations are applied forward only; to go back, restore the earlier `metadata.db` backup together with the older code.

If you change `BC_UID`/`BC_GID` in `.env`, rebuild (they are image build arguments) and re-own `BACKUP_ROOT` and `./secrets`. Changing `RESTORE_PG_MAJOR` recreates `restore-db` (its data is ephemeral). The restic version is pinned in `backend/Dockerfile`.

## Disk full

Symptoms: `insufficient free space` job failures, `low_storage` alert, Overview storage warning, or write errors.

1. Do not delete anything inside `verified/`, `repositories/` or `data/` by hand.
2. `du -sh "$BACKUP_ROOT"/*` to see where the space is.
3. Reclaim safely, in this order:
   * `quarantine/`: remove analysed failures (`rm -rf "$BACKUP_ROOT/quarantine/<source>/<job>"`);
   * `recovery/`: remove old exports and `recovery/.scratch/*` (leftovers of interrupted jobs; only when no job is running);
   * `staging/<source>/<job-id>` directories of failed jobs (the scheduler removes them after 7 days); never delete `staging/<source>/_mirror` casually: it makes transfers incremental and the next run would re-download everything (deleting it is safe for correctness, costly for time and bandwidth);
   * apply retention after a dry run ([Retention](#retention)); with restic this frees space only when the repository is pruned, which the retention job does;
   * `restic-cache` in `data/` (a cache; removable when no job runs).
4. Still short: enlarge the filesystem or add a disk, or reduce `retention` for large sources.
5. Run `backup-center preflight --local-only`, then a manual backup.

## Restoring after host loss

Follow [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md) section 6 (rebuild) and section 4 (recover data without the application). Restore `./secrets/restic_password` **before** running `init-storage.sh`.

## Storage health and maintenance windows

Storage, Storage health lists every location (data/metadata, verified, repositories, staging, quarantine, recovery, exports, logs) with its mount point, marker and free space, and warns about: a missing directory or marker (typically a mount that did not come up), low space, metadata and backups on the same filesystem, no metadata backup, no enabled offsite repository (all data on one host), and a reminder to keep the restic password, signing key and offsite key in off-host escrow (not checkable automatically).

`BC_MAINTENANCE_WINDOW="01:00-05:00"` (application timezone, may wrap midnight) makes the scheduler start heavy jobs, retention with prune and repository checks, only inside the window. Manual runs and backups are never deferred, and an unset or malformed value means no restriction.

## Retention

Retention is configured per source (`daily`, `weekly`, `monthly`, `yearly`; defaults 14/8/12/2). The planner (`storage/retention.py`) works on snapshots that exist and are not expired:

* **hourly N** (default 0 = off): keep the **newest** snapshot of each of the N most recent clock hours that have snapshots (calendar hours in `BC_TIMEZONE`). Use it with several backup times per day; without it only the last backup of each day survives retention.
* **daily N**: keep the **newest** snapshot of each of the N most recent days that have snapshots. Days are calendar days in `BC_TIMEZONE`. If a day has several snapshots (a manual run, or a source with several `schedule.times`), only the newest of that day counts for this rule; the others are removed unless another rule keeps them. Multiple daily times therefore protect against losing up to a day of data between backups, but only the last backup of each day is kept long term.
* **weekly N / monthly N / yearly N**: the newest snapshot of each of the N most recent ISO weeks / months / years that have snapshots.
* The **newest verified snapshot** ("last known-good") is always kept, even if all counts are zero. Snapshots flagged `suspect` by [completeness checks](BACKUP_CONFIGURATION.md#directories) (empty or shrunken backups) are ignored by every rule above: they never evict clean snapshots and are never the last known-good. They are removed only after a newer clean snapshot exists. The retention preview lists them as `suspect_snapshots`.
* **Pinned** snapshots are never removed; snapshots used by an active export, verify or restore-test job are protected.
* Counts are periods that have snapshots, not calendar spans: after a gap of 10 days, `daily: 14` still keeps 14 snapshots, reaching back further than 14 days.
* Quarantined data never is a snapshot and is not subject to retention.

**What the UI shows.** The retention preview lists full snapshot IDs, why each kept snapshot is kept, which repositories hold a read-back verified offsite copy of each snapshot, and a red warning when a snapshot to be removed has **no** offsite copy (removing it destroys the only copy of that point in time). A finished retention job is labelled *maintenance* and shows the scheduled backup it followed, the snapshots expired, their logical size and the same only-copy warning; it never means a new backup was created. A snapshot page shows its top-level contents (each database and directory with file count and size), where the data lives (restic keeps content in `repositories/`, `verified/` holds only manifests, checksums and reports) and, when a file search finds nothing, the reason (no indexed files, or no path contains the text; search is by path, not by file content).

**Dry run** (changes nothing):

```bash
docker compose exec worker backup-center retention --dry-run [--source ID]
# or UI: Storage, retention preview; API: GET /api/v1/storage/retention/preview?source_id=ID
```

It prints how many snapshots would be kept/removed and lists each removal with size. The result is `blocked` while a backup of that source is in `REPOSITORY_COMMIT`. In restic mode the space actually reclaimed is only known after pruning (deduplicated data shared with kept snapshots is not freed).

**Apply**:

```bash
docker compose exec worker backup-center retention --apply [--source ID]
# or UI (admin): Storage, apply retention, confirm; API: POST /api/v1/storage/retention/apply {"source_id":"ID","confirm":true,"prune":true}
```

This enqueues a `retention` job per source. The job occupies the source: the CLI exits with code 4 if the source already has an active job, and the API lists such sources in `skipped_busy`. The plan is recomputed when the job runs. For each snapshot to remove, in restic mode `restic forget <snapshot-id>` is run for exactly that id, the snapshot's directory in `verified/` is deleted, the database row is marked `expired` and an audit row `retention.delete` is written. If anything fails the job stops at once; remaining snapshots are untouched. After the last removal, with `prune: true`, `restic prune` runs if at least one of the removed snapshots was a restic snapshot (decided per snapshot, not by the current `STORAGE_MODE`) and reclaims space. Filesystem-mode snapshots are deleted directly and need no prune.

**Automatic**: after a *scheduled* backup completes successfully, the scheduler enqueues a retention job with prune on its next maintenance pass (every 5 minutes, when the source is idle). Manual and CLI backups do not trigger retention.

**Repository prune by hand** (only while no job is active for that source and the scheduler/worker are idle; `restic prune` takes an exclusive lock):

```bash
docker compose exec worker env RESTIC_REPOSITORY=/backups/repositories/<source-id> \
  RESTIC_PASSWORD_FILE=/run/secrets/restic_password RESTIC_CACHE_DIR=/app/data/restic-cache restic prune --dry-run
```

Stale locks after a crash: `restic unlock` (same environment); it only removes locks of dead processes.

## Scheduled maintenance

The leader scheduler runs these in a pass every 5 minutes (they only start for a source with no active job):

| Task | Frequency |
| --- | --- |
| connection test (updates the source health) | hourly |
| repository check | metadata 7 days, sampled 30 days, full 90 days (first one is due one interval after the first snapshot); filesystem mode: full only |
| retention | after each successful scheduled backup |
| `missing_backup` alert | when the newest snapshot is older than `BC_FRESHNESS_HOURS` (30) and the schedule is enabled; also for an enabled-schedule source that never produced a snapshot once it is older than `BC_FRESHNESS_HOURS`; resolves automatically |
| `low_storage` alert | free space below the reserve, or `verified/` inaccessible |
| staging cleanup | job trees of failed jobs (kept for diagnosis) older than `BC_FAILED_STAGING_DAYS` (7) and trees of unknown job ids; cancelled jobs remove theirs immediately; never `_mirror` and never quarantine |
| housekeeping | worker heartbeat rows older than 1 day, expired sessions, login attempts older than 2 days |

## Monitoring

### Health endpoints

| Endpoint | Meaning |
| --- | --- |
| `GET /api/v1/health` | liveness of the API process (200) |
| `GET /api/v1/readiness` | 200 only if the database answers and the storage check passes (markers present, `staging`/`verified` on the same filesystem; the free-space reserve is not part of readiness); otherwise 503 with the failing check |
| container health | api: HTTP health; worker and scheduler: `backup-center healthcheck <component>` (heartbeat younger than 120 s); frontend: `/nginx-health`; restore-db: `pg_isready` |

### Prometheus metrics

`GET /api/v1/metrics` returns Prometheus text. It is served by the API on the internal network only: the bundled nginx answers 404 for it. Optionally set `BC_METRICS_TOKEN_FILE` (a file path inside the api container, for example a Compose secret or a file under `data/`): while that file exists, requests need `Authorization: Bearer <contents of the file>` and get 401 otherwise. Without the setting there is no application-level authentication.

| Metric | Type | Labels | Meaning |
| --- | --- | --- | --- |
| `backup_center_last_verified_backup_timestamp_seconds` | gauge | `source` | Unix time of the newest snapshot (only sources that have one) |
| `backup_center_last_verified_backup_age_seconds` | gauge | `source` | age of the newest snapshot |
| `backup_center_jobs` | gauge | `state` | number of jobs per state (all history) |
| `backup_center_heartbeat_age_seconds` | gauge | `component` (`worker`, `scheduler`) | seconds since the last heartbeat (one series per live worker process) |
| `backup_center_failed_jobs_24h` | gauge | | jobs `FAILED` or `QUARANTINED` that finished in the last 24 h |
| `backup_center_storage_free_bytes`, `backup_center_storage_total_bytes` | gauge | | filesystem holding `verified/` |

Scrape options:

```bash
# a) one-off or from cron (e.g. into node_exporter's textfile collector)
docker compose exec -T api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/v1/metrics').read().decode())"
# with BC_METRICS_TOKEN_FILE set: urllib.request.Request(url, headers={'Authorization': 'Bearer <token>'})
```

```yaml
# b) attach a scraper to the internal network (docker-compose.override.yml)
services:
  prometheus:
    image: prom/prometheus
    networks: [appnet, edge]            # edge only to publish the Prometheus UI
    ports: ["127.0.0.1:9090:9090"]
    volumes: ["./prometheus.yml:/etc/prometheus/prometheus.yml:ro"]
```

```yaml
# prometheus.yml
scrape_configs:
  - job_name: backup-center
    metrics_path: /api/v1/metrics
    static_configs: [{ targets: ["api:8000"] }]
```

Alert examples:

```
backup_center_last_verified_backup_age_seconds > 30 * 3600
backup_center_heartbeat_age_seconds{component="worker"} > 180
absent(backup_center_heartbeat_age_seconds{component="scheduler"})
backup_center_failed_jobs_24h > 0
backup_center_storage_free_bytes / backup_center_storage_total_bytes < 0.10
```

A metrics endpoint only helps while Backup Center runs. For a complete outage use the external check below.

### Notifications

Configure in Settings, Notifications (admin): events, providers, de-duplication window, test.

| Event | Severity | Default | Raised when |
| --- | --- | --- | --- |
| `backup_success` | info | off | a backup completed (also with warnings) |
| `backup_failed` | error | on | a backup (or retention/other) failed permanently or exhausted retries |
| `checksum_mismatch` | critical | on | an integrity failure other than restore failure or repository corruption (quarantine) |
| `restore_failed` | critical | on | restore test or application checks failed |
| `missing_backup` | error | on | newest snapshot older than `BC_FRESHNESS_HOURS` |
| `low_storage` | warning | on | free space below the reserve or storage unavailable |
| `source_unreachable` | error | on | SSH network failures exhausted retries |
| `repository_corruption` | critical | on | a repository check failed |
| `repeated_warnings` | warning | on | the last 3 backups of a source all finished with warnings; clears at the next clean backup |
| `shrinking_backup` | error | on | the newest snapshot is flagged by [completeness checks](BACKUP_CONFIGURATION.md#directories) (empty or shrunken); clears when a later snapshot is clean |
| `repository_check_failed` | error | on | the last two repository checks of a source failed |
| `recovery_drill_failed` | error | on | the latest offsite recovery drill of a source failed; clears when a later drill passes |
| `offsite_stale` | error | on | no completed offsite copy within twice the loosest assigned RPO |
| `metadata_backup_stale` | error | on | metadata backups are enabled but stale, failing or cannot be encrypted |

Providers: **email** (SMTP host/port, optional STARTTLS, username, password, from, recipients), **Telegram** (bot token, chat id), **webhook** (POST of JSON `{event, severity, title, message, source_id, ts}` with an optional shared secret in header `X-Backup-Center-Secret`). Only the webhook can be exercised without third-party accounts (point it at any HTTP receiver you control); the email and Telegram senders are implemented but need your accounts. Secrets are stored write-only (`data/secrets/_notify`). Provider errors are logged, never fatal.

De-duplication: per `event:source` key, a non-info notification is suppressed while an alert is active and the last one was sent less than `dedup_window_minutes` (default 360) ago; a later success resolves `backup_failed`, `source_unreachable` and `missing_backup`. `backup_success` is never de-duplicated (key includes the job id). When no provider is enabled the alert is still recorded (visible on the dashboard and in Activity, Alerts) but no de-duplication window starts, so enabling a provider later still notifies about an ongoing problem. `backup-center admin clear-alerts` clears all de-duplication state.

**Quiet hours and escalation** (Settings, Notifications). During the quiet window (local time in the chosen timezone, may wrap midnight) non-critical alerts are recorded and shown but not sent; they are delivered at the next maintenance run after the window closes. Critical alerts are never held back. With `escalate_after_minutes` > 0, an error or critical alert that nobody acknowledged within that time is sent once more, marked ESCALATED. Acknowledging an alert (Activity, Incidents) stops escalation but keeps it visible; acknowledgement and escalation state are cleared when the alert resolves, so a recurrence is a new incident.

**Incidents.** Activity, Incidents lists every active alert with its source, the latest failed job (stage, error code, redacted message), the last good snapshot and the recommended next check.

The recorded alert states are in Activity, Alerts.

### Detect a complete Backup Center outage

Built in: set `BC_HEARTBEAT_URL` to an https ping URL (healthchecks.io or a self-hosted instance). The scheduler pings it every maintenance run (about every 5 minutes) **only while the scheduler and a worker both have a fresh heartbeat**, so the monitor alerts when this host, the scheduler or the worker stops. The URL is treated as a secret and never logged; plain http is refused. The host-side script below is still worthwhile because it also checks snapshot age and the mount from outside the application.

Notifications are sent by Backup Center itself, so they cannot report that it is dead. Run an independent check on the host (or, better, another machine) and a dead-man's switch: a monitor that expects a periodic ping and alerts when pings stop (healthchecks.io or a self-hosted instance).

```bash
#!/usr/bin/env bash
# /usr/local/sbin/bc-check-fresh
# Pings the monitor only if every source has a published snapshot newer than MAX_AGE_HOURS
# and the backup disk is mounted. If this host, the disk or Backup Center dies, pings stop.
set -uo pipefail
. /opt/backup-center/.env                      # BACKUP_ROOT
MAX_AGE_HOURS="${MAX_AGE_HOURS:-30}"
PING_URL="${PING_URL:?set PING_URL, e.g. https://hc-ping.com/<uuid>}"

fail() { echo "bc-check-fresh: $*" >&2; curl -fsS -m 10 --retry 3 -o /dev/null "$PING_URL/fail" || true; exit 1; }

mountpoint -q "$BACKUP_ROOT" || fail "BACKUP_ROOT is not a mount point"
now=$(date +%s); found=0
for sdir in "$BACKUP_ROOT"/verified/*/; do
  [ -d "$sdir" ] || continue
  src=$(basename "$sdir"); found=1
  newest=$(find "$sdir" -type f -name manifest.json -printf '%T@\n' 2>/dev/null | sort -n | tail -1)
  [ -n "$newest" ] || fail "$src: no snapshot found"
  age_h=$(( (now - ${newest%.*}) / 3600 ))
  [ "$age_h" -le "$MAX_AGE_HOURS" ] || fail "$src: newest snapshot is ${age_h}h old (limit ${MAX_AGE_HOURS}h)"
done
[ "$found" = 1 ] || fail "no sources under $BACKUP_ROOT/verified"
curl -fsS -m 10 --retry 3 -o /dev/null "$PING_URL"
```

```
# crontab of a user that can read BACKUP_ROOT (it is 0700 and owned by BC_UID)
*/30 * * * * PING_URL=https://hc-ping.com/<uuid> /usr/local/sbin/bc-check-fresh
```

Configure the monitor with a period of 30 minutes and a grace of about an hour. The script checks the snapshot publication time (the `manifest.json` file time, set when the snapshot was committed) without needing the application, Docker, or the database; it does not prove that the snapshot restores. For restore status use the application's metrics or `backup-center status`. Also monitor your offsite copy job, the `metadata.db` backup job and disk health (SMART) the same way.

### Container log rotation

Docker's default `json-file` driver does not rotate. Configure it in `/etc/docker/daemon.json` (`"log-driver": "json-file", "log-opts": {"max-size": "20m", "max-file": "5"}`) and restart Docker, or the logs will grow without bound.

## GitLab (application-aware) sources

Daily: *Applications* page: backup age against RPO, retries, missing dependencies, offsite state. Weekly: open the latest job's *Backup execution* timeline and check that `generate` ran once (`generated 1×`). Monthly (or after a GitLab upgrade): run a **restore verification** on the separate restore host; until one passes the backup is shown as not proven restorable. After every GitLab upgrade run a manual backup and check that the version in the snapshot matches. Details and troubleshooting: [APPLICATION_AWARE_BACKUP.md](APPLICATION_AWARE_BACKUP.md).

## Read-only Backup Export servers

Daily: the *Read-only Export* page. Read **three separate things** for each source: the SFTP chip (what Backup Center observed), *exports on schedule / no new export / server reports a failure* (what the production server did), and *up to date / import lagging* (what was imported). Weekly: confirm `backup-export doctor` still passes on each server and that a restore verification of an imported PostgreSQL export passed recently. After a Backup Center outage the backlog is imported automatically, oldest first. Key rotation, emergency revocation, migration and rollback: [READ_ONLY_EXPORT.md](READ_ONLY_EXPORT.md).

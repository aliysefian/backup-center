# Architecture

Backup Center is a self-hosted, pull-based backup and disaster-recovery platform for remote PostgreSQL databases and file trees. A single backup server connects to each production server over SSH, pulls database dumps and directory contents, verifies them in several independent ways, and publishes them as immutable, signed snapshots on local storage. Production servers never hold credentials for the backup server.

This document describes what the code does. Where something is a limitation it is stated as such.

## 1. Design goals

| Goal | How it is met |
| --- | --- |
| A backup is only called "verified" if it was checked | Multi-level verification pipeline; anything that fails integrity is quarantined and never becomes a snapshot |
| Never overwrite or corrupt good backups | Build in staging, publish with one atomic `rename(2)` on the same filesystem; retention never removes the last known-good snapshot |
| Survive crashes and restarts | Durable job queue in SQLite, leases, heartbeats, idempotent resume |
| Recover without the application | Plain restic repositories (or plain files) + signed manifest + standard PostgreSQL tools |
| Small attack surface | One host, no docker socket, no privileged containers, `cap_drop: ALL`, segmented networks |
| Honest reporting | Not-tested is never shown as passed; consistency guarantees are recorded in every report |

## 2. Component diagram

```
                         operator browser / curl
                                   |  HTTP(S)
                                   v
   +---------------------- network: edge ----------------------+
   |  frontend (nginx-unprivileged, :8080 published as APP_PORT)|
   |   - serves the built SPA                                   |
   |   - proxies /api/ -> api:8000 (404 for /api/v1/metrics)    |
   +------------------------------+-----------------------------+
                                  | network: appnet (internal)
                                  v
   +--------------------------  api  --------------------------+      network: egress
   |  FastAPI + uvicorn :8000 (REST, SSE, auth, RBAC, audit)    |--->  (ssh-keyscan, test notification)
   |  reads verified/ repositories/ staging/ quarantine/ (ro)   |
   +------------------------------+-----------------------------+
                                  |  SQLite (WAL)  BACKUP_ROOT/data/metadata.db
          +-----------------------+------------------------+
          |                       |                        |
          v                       v                        v
   +-------------+        +---------------+        +----------------+
   |  scheduler  |        |    worker     |        |   init (once)  |
   |  leader     |        |  claims jobs, |        |  migrations,   |
   |  lock,      |        |  runs pipeline|        |  storage dirs, |
   |  enqueue,   |        |  rsync / ssh  |        |  first admin,  |
   |  maintenance|        |  restic       |        |  seed sources  |
   +------+------+        +---+-------+---+        +----------------+
          | egress            |       | restorenet (internal)
          v                   |       v
   notifications              |   +-----------+
   (SMTP/Telegram/webhook)    |   | restore-db|  PostgreSQL on tmpfs,
                              |   +-----------+  no route out, no published port
                              | egress
                              v
                   production servers (SSH :22)
                   - rsync, sha256sum, pg_dump / docker exec
```

Networks (see `docker-compose.yml`):

| Network | Type | Members | Purpose |
| --- | --- | --- | --- |
| `edge` | regular bridge | frontend | publishes `APP_PORT` |
| `appnet` | internal | frontend, api | UI to API |
| `core` | internal | init, worker, scheduler | no outbound access by itself |
| `restorenet` | internal | worker, restore-db | restore tests only |
| `egress` | regular bridge | api, worker, scheduler | outbound: production servers, notification providers |

## 3. Processes

All Python services run the same image (`backup-center-backend:local`) with different commands.

| Service | Command | Responsibility |
| --- | --- | --- |
| `init` | `backup-center admin init` | One-shot. Create missing storage dirs (never markers: those are created only by `init-storage.sh`), run Alembic migrations, create the first admin if no user exists, seed sources from `config/backup.yaml` (existing ids are not overwritten), then verify markers and permissions (`check_storage` without the free-space rule) and exit non-zero with `storage not ready` if they are missing. All other Python services depend on `service_completed_successfully`. |
| `api` | `backup-center serve` | REST API under `/api/v1`, SSE job events, sessions/CSRF/RBAC, audit log, snapshot browsing and downloads, Prometheus text at `/api/v1/metrics`. Never contacts production servers except `ssh-keyscan` for host-key discovery. |
| `worker` | `backup-center worker` | Claims jobs from the queue and executes them (backup, connection test, verify, restore test, repository check, export, retention). Holds production SSH credentials, the restic password, the signing key and the restore-db password. |
| `scheduler` | `backup-center scheduler` | Leader-locked. Computes persistent next-run times and enqueues jobs. Periodic maintenance: freshness alerts, hourly connection tests, repository checks, retention after scheduled backups, storage alerts, staging cleanup. It never executes backups. |
| `restore-db` | stock `postgres` image | Isolated scratch PostgreSQL (`fsync=off`, data on tmpfs) used only by restore tests. |
| `frontend` | nginx | Static SPA and reverse proxy. |

## 4. Code layout (modular monolith)

One Python package, `backup_center` (`backend/src/backup_center`), with internal layering instead of microservices:

| Package | Contents |
| --- | --- |
| `core` | `config.py` (environment `Settings` with prefix `BC_`, and the validated source schema), `db.py` (SQLite engine), `paths.py` (path-safety helpers), `logging.py` (JSON logs with redaction) |
| `models` | SQLAlchemy entities; the `jobs` table doubles as the durable queue |
| `services` | `jobs` (queue), `sources` (CRUD, secret files, YAML import), `snapshots`, `retention`, `bootstrap` |
| `backup` | `pipeline.py` (stage functions), `preflight.py` (checks) |
| `providers` | `ssh/` (OpenSSH subprocess wrapper, fixed remote operations), `rsync/`, `postgresql/` (remote adapters and local client selection), `proc.py` (argv-only subprocess runner) |
| `verification` | SHA-256 and inventory comparison, archive checks, manifest build/sign/verify |
| `recovery` | isolated restore test |
| `storage` | layout/markers/atomic publish, restic wrapper, GFS retention planner |
| `worker`, `scheduler` | process loops |
| `api` | FastAPI app and routes |
| `security` | Argon2id, sessions, CSRF, RBAC, login rate limiting, audit helper |
| `monitoring` | notifications, Prometheus rendering |
| `cli` | Typer CLI (`backup-center`) |

Every entry point (UI, API, CLI, scheduler) goes through the same services and the same persistent queue.

## 5. Job state machine

States are defined in `models/entities.py`.

| Group | States |
| --- | --- |
| Waiting | `QUEUED`, `RETRYING` |
| Running (backup pipeline order) | `PREFLIGHT`, `SOURCE_PREPARATION`, `DATABASE_BACKUP`, `FILE_TRANSFER`, `CHECKSUM_VERIFICATION`, `ARCHIVE_VERIFICATION`, `RESTORE_TEST`, `REPOSITORY_COMMIT` |
| Transitional | `INTERRUPTED` |
| Terminal | `COMPLETED`, `COMPLETED_WITH_WARNINGS`, `FAILED`, `CANCELLED`, `QUARANTINED` |

`ACTIVE_STATES` = waiting + running. A job in an active state occupies its source.

```
 enqueue
    |
    v
 QUEUED --claim--> PREFLIGHT --> SOURCE_PREPARATION --> DATABASE_BACKUP --> FILE_TRANSFER
    ^                                                                            |
    |                                                                            v
    |   COMPLETED <--+                                              CHECKSUM_VERIFICATION
    |                |-- REPOSITORY_COMMIT <-- RESTORE_TEST <-- ARCHIVE_VERIFICATION
    |   COMPLETED_WITH_WARNINGS <-+

 from any running state:
   transient failure (network, rsync 10/12/30/35/255, timeout)  --> RETRYING --(backoff, claim)--> PREFLIGHT
                                                                    (retries exhausted -> FAILED)
   permanent failure (config, missing required resource, ssh auth/host key, storage) --> FAILED
   IntegrityFailure (checksum, invalid dump, restore failure, unstable files with fail_on_unstable)
                                                                 --> QUARANTINED   (backup jobs)
                                                                 --> FAILED        (other job kinds)
   cancel requested                                              --> CANCELLED
   lease expired / worker lost                                   --> INTERRUPTED --> QUEUED (resume)
                                                                                 --> FAILED   (attempt > retry_attempts)
                                                                                 --> CANCELLED (if cancel was requested)
   graceful worker shutdown (SIGTERM)                            --> INTERRUPTED --> QUEUED (attempt not consumed)
 QUEUED / RETRYING + cancel                                      --> CANCELLED
```

Every transition is written to `job_transitions` and as a `state` event to `job_events`.

Other job kinds reuse the same machine but only enter one running state: `connection_test` (PREFLIGHT), `verify` (CHECKSUM_VERIFICATION), `restore_test` (RESTORE_TEST), `repository_check` (ARCHIVE_VERIFICATION), `export` and `retention` (REPOSITORY_COMMIT). Their terminal state is `COMPLETED` or `FAILED`.

`COMPLETED_WITH_WARNINGS` is chosen at commit when the job recorded any warning, or the restore test did not pass (for example it was disabled), or any file was not individually verified. See [INTEGRITY_VERIFICATION.md](INTEGRITY_VERIFICATION.md).

## 6. Queue, lease, heartbeat, stale recovery

* **Enqueue** (`services/jobs.py:enqueue`) inserts a `QUEUED` job (plus its first transition and event). It raises `ActiveJobExists` when the source already has an active job (except `connection_test`).
* **Claim** (`claim_next`) runs in one transaction: it counts running jobs with an unexpired lease and refuses when `BC_MAX_PARALLEL_JOBS` (default 1) is reached; otherwise it selects the oldest `QUEUED`/`RETRYING` job whose `available_at <= now`, sets `lease_owner`, `lease_expires_at = now + BC_LEASE_SECONDS` (default 90 s), increments `attempt` and moves it to `PREFLIGHT`.
* **Heartbeat**: a worker thread every `BC_HEARTBEAT_SECONDS` (default 15 s) extends the lease of its current job and updates the `worker:<owner>` row in `heartbeats`. If the lease update affects no row the lease was lost; the context is flagged and the job stops at the next checkpoint.
* **Stale recovery** (`recover_stale`) is called by every worker loop iteration and every scheduler tick. A running job with `lease_expires_at < now` becomes `INTERRUPTED` and then: `CANCELLED` if cancel was requested; `QUEUED` with `retry_count += 1` and a delay of `min(backoff, 120 s)` while `attempt <= BC_RETRY_ATTEMPTS`; otherwise `FAILED` (`error.code = interrupted`).
* **Retry backoff**: `BC_RETRY_BASE_SECONDS` (default 60) doubled per retry, capped at 3600 s, with +/-20 percent jitter. Transient failures become `RETRYING` until `retry_count > BC_RETRY_ATTEMPTS` (default 3), then `FAILED`.
* **Graceful shutdown**: on SIGTERM the worker flags the current job; at the next checkpoint it becomes `INTERRUPTED` and is re-queued without consuming an attempt. Compose gives the worker `stop_grace_period: 120s`. If the job does not reach a checkpoint in time the container is killed and the lease expiry path above applies.
* **Resume** is idempotent: directory mirrors in staging make the next rsync incremental, remote per-job directories are recreated, and a job whose snapshot directory already exists in `verified/` only finalises metadata.

## 7. Per-source exclusivity

At most one active job per source is enforced twice:

1. `enqueue` checks inside `BEGIN IMMEDIATE`, so writers are serialised.
2. A partial unique index on `jobs` is the database-level backstop: `uq_one_active_job_per_source` on `(source_id)` `WHERE state IN (<active states>) AND kind <> 'connection_test'`.

Consequence worth knowing: *every* job kind except `connection_test` (verify, restore test, repository check, export, retention) occupies the source. If a scheduled backup falls due while a maintenance job (repository check, retention, verify, export, restore test) holds the source, the scheduler defers it and retries on every tick (10 s) instead of skipping it, until the misfire grace period (6 h) is exceeded and the misfire policy applies. If a *backup* is already active or queued, the scheduled run is skipped. See [OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md).

Scheduled runs are additionally de-duplicated by `jobs.schedule_key` (unique), set to `<source_id>:<due-time-iso>`.

## 8. SQLite, WAL and `BEGIN IMMEDIATE`

The metadata database is `BACKUP_ROOT/data/metadata.db` (`core/db.py`):

* `PRAGMA journal_mode=WAL`, `synchronous=NORMAL`, `foreign_keys=ON`, `busy_timeout=30000`.
* The driver's implicit transaction handling is disabled and every SQLAlchemy transaction starts with `BEGIN IMMEDIATE`, taking the write lock up front. This makes job claiming race-free and avoids lock-upgrade deadlocks between api, worker and scheduler, which are separate processes sharing the file.
* Alembic migrations (`backend/migrations`) are applied by the `init` service on every start.

Trade-off: SQLite is simple and needs no extra service, but it limits the system to one host with a local filesystem (no NFS/SMB for `data/`) and no high availability.

## 9. Server-Sent Events and replay

`GET /api/v1/jobs/{id}/events` streams the append-only `job_events` table. Each row has a monotonically increasing integer `id`, used as the SSE `id:`.

* On connect the server starts at `Last-Event-ID` (header, as sent automatically by `EventSource` on reconnect) or the `last_event_id` query parameter, else 0, so a reconnecting client replays everything it missed.
* The generator polls the table about every 0.7 s, emits event types `log`, `state`, `progress`, a `job` snapshot (state, bytes, speed) after each batch, sends `: keepalive` comments every 15 s of idleness, and a final `end` event when the job is terminal.
* The API opens a short database session per poll instead of holding a transaction for the life of the stream.
* nginx disables buffering for this route (`proxy_buffering off`, 1 h read timeout).

## 10. Storage modes and atomic publication

Directories under `BACKUP_ROOT` (bind-mounted at fixed paths in the containers): `data`, `staging`, `verified`, `quarantine`, `repositories`, `recovery`, `logs` (plus `exports`, created by `init-storage.sh` but not mounted by Compose). Each has a `.backup-center-marker`. Details: [STORAGE_CONFIGURATION.md](STORAGE_CONFIGURATION.md).

Staging layout: `staging/<source>/<job_id>/` holds the job's artifacts; `staging/<source>/_mirror/<directory>/` is the persistent rsync mirror (kept between runs; this is what makes transfers incremental).

**`STORAGE_MODE=restic`** (default). At commit the job directory is stored with `restic backup` into `repositories/<source_id>` (one encrypted repository per source, shared password file). `verified/<source>/YYYY/MM/DD/HHMMSS-<job_id>/` then contains only metadata: `manifest.json`, `manifest.sig`, `checksums.sha256`, `verification.json`, `snapshot.json` (restic snapshot id, repository, base path), `backup-report.json`. The metadata is assembled in `verified/.tmp-<job_id>` and published with one rename.

**`STORAGE_MODE=filesystem`**. The whole job directory (databases, directory trees as hard-link copies of the mirror, manifest files, report) is renamed into `verified/<source>/YYYY/MM/DD/HHMMSS-<job_id>/`. Directory files are hard links to the mirror's files, so unchanged files are stored once across snapshots (rsync replaces a changed file with a new inode, leaving older snapshots untouched); database dumps are stored per snapshot. The snapshot is directly readable with standard tools. Hard links only work within one filesystem; otherwise the code falls back to copying.

Publication flow (`storage/layout.py: atomic_publish`):

1. Build and verify everything in `staging/` (or `verified/.tmp-*` for the restic metadata).
2. Refuse if the destination exists or if source and destination are on different filesystems (`st_dev`).
3. `os.rename(src, dest)`, then `fsync` the parent directory.
4. Only then insert the `snapshots` and `snapshot_files` rows.

A crash before step 3 leaves no snapshot; a crash after step 3 and before step 4 is healed on resume ("already published; finalising metadata only", signature re-checked). Time in the path uses `BC_TIMEZONE` (`APP_TIMEZONE`).

Failed integrity: `staging/<source>/<job_id>` is moved to `quarantine/<source>/<job_id>/` with a `FAILURE.json`.

## 11. Data model overview

| Table | Purpose |
| --- | --- |
| `users`, `sessions`, `login_attempts` | accounts (Argon2id hash, role, `must_change_password`), hashed session tokens with CSRF token, rate-limit records |
| `sources`, `source_revisions` | source configuration as JSON with a revision counter; every change creates a revision; a job runs with the revision it was enqueued with |
| `jobs` | queue and job record: kind, trigger, state, lease fields, attempt/retry counters, progress, error, warnings, result, stage durations, `schedule_key` |
| `job_transitions`, `job_events` | state history; append-only log/progress/state events (SSE source) |
| `job_resources` | per-resource verification matrix: `transfer`, `sha256`, `archive`, `restore`, `application` |
| `snapshots`, `snapshot_files` | published snapshots (`verified` / `verified_with_warnings` / `expired`, pinned flag, restic id, manifest hash) and their file index with SHA-256 |
| `verifications` | results of re-verification, restore tests and repository checks (kind, level, status) |
| `recovery_requests` | export / restore-test requests |
| `heartbeats`, `leases` | component liveness; scheduler leader lease |
| `audit_log` | who did what (see [SECURITY.md](SECURITY.md)) |
| `settings`, `alert_state` | UI-managed settings (notification policy, defaults); notification de-duplication |

## 12. Sequence of a backup run

```
scheduler/UI/CLI     queue(SQLite)     worker                production host           restore-db   storage
      |  enqueue ------->|                |                        |                      |           |
      |                  |<-- claim ------|                        |                      |           |
      |                  |  PREFLIGHT     |-- local checks (markers, space, tools, restore-db)          |
      |                  |                |-- ssh true, tool/db/dir checks ->|             |           |
      |                  |  SOURCE_PREP   |-- mkdir bc-<job> ------>|  (+ freeze/snapshot hook)       |
      |                  |  DATABASE_BKP  |-- pg_dump -> file ----->|  sha256sum on source |          |
      |                  |  FILE_TRANSFER |<-- rsync dumps ---------|                      |           |
      |                  |                |<-- rsync dir -> staging/_mirror (retry if files change)   |
      |                  |  CHECKSUM      |-- sha256 local vs source, inventory diff, symlink check   |
      |                  |  ARCHIVE       |-- pg_restore --list, tar/zip/gz tests          |           |
      |                  |  RESTORE_TEST  |-- create temp DB, pg_restore, checks --------->|           |
      |                  |  REPO_COMMIT   |-- manifest + HMAC, restic backup / rename --------------->|
      |                  |  COMPLETED     |-- (unfreeze hook ran after FILE_TRANSFER) rm remote bc-<job> ->|
      |                  |                |-- notify, insert snapshot rows                            |
```

Stage by stage detail is in [INTEGRITY_VERIFICATION.md](INTEGRITY_VERIFICATION.md) and [BACKUP_CONFIGURATION.md](BACKUP_CONFIGURATION.md).

## 13. Key design decisions and trade-offs

| Decision | Rationale | Trade-off |
| --- | --- | --- |
| Pull over SSH, no agent on production | No inbound path to the backup server; only an SSH account is needed | Requires an SSH user with read access plus GNU userland and rsync (and PostgreSQL client tools or docker) on the production host |
| Modular monolith, one image | Few moving parts for a single-host product | Components share a database file and a uid; isolation relies on mounts and networks, not separate credentials |
| SQLite WAL + `BEGIN IMMEDIATE` as queue | No broker to operate; transactional claim | Single host, local disk only, no HA |
| Lease + heartbeat instead of locks | Worker crashes recover automatically | Recovery takes up to the lease duration (90 s default) |
| Partial unique index per source | Overlap impossible even if application code is wrong | Maintenance jobs also block backups of that source |
| Stage, verify, then atomic rename | Readers never see half-written snapshots | `staging` and `verified` must be on one filesystem |
| Quarantine, not delete | Evidence for diagnosis | Must be purged manually (nothing removes it) |
| restic by default | Encryption, dedup, native integrity checks, restorable with a stock binary | The persistent plaintext mirror in `staging/_mirror` still exists on the same disk; use full-disk encryption if the disk may be stolen |
| Restore test into scratch PostgreSQL | Proves dumps load | Does not prove roles, ownership, privileges or application recovery |
| HMAC-signed manifest | Detects accidental or partial tampering of stored snapshots | The key lives on the same host; it does not protect against an attacker who controls the Backup Center host |
| Direct production restore not implemented | A one-click overwrite of production is dangerous | Recovery is an export plus a documented manual procedure |

## 14. Optional offsite architecture

Verified local snapshots may be replicated asynchronously to multiple independent S3-compatible repositories. A second durable SQLite queue and a worker thread handle uploads without occupying the local source backup slot. Each encrypted artifact is read back and checked against the signed local manifest before an HMAC-signed completion marker is written. Cloud recovery points are discovered from those markers even after loss of the original metadata database. See [OFFSITE_STORAGE.md](OFFSITE_STORAGE.md) for storage layout, security boundaries, migrations, and current limitations.

## Application-aware backups

A provider contract (`providers/application/base.py`: discover, validate, preflight, prepare, create_backup, discover_artifacts, capture_configuration, verify, describe, cleanup) lets an application produce its own consistent backup. The generic runner (`providers/application/runner.py`) persists nine stage checkpoints per job in `application_executions`, so a retry, a worker restart or a lost SSH connection resumes instead of regenerating; the GitLab provider runs `gitlab-backup create` detached on the host and reconciles it from pid/exit files and `docker top`. Storage, retention, signed manifests, notifications and offsite replication are the existing components. Snapshots gain `consistency_class`, `verification_class` and `application` (migration 0008). Full description: [APPLICATION_AWARE_BACKUP.md](APPLICATION_AWARE_BACKUP.md); audit and root-cause analysis: [application-aware-backup-audit.md](application-aware-backup-audit.md).

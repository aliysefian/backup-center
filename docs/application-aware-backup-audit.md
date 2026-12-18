# Application-aware backup: codebase audit and implementation plan

Status: audit written first (Phase 0); the feature is now implemented, see [APPLICATION_AWARE_BACKUP.md](APPLICATION_AWARE_BACKUP.md) for the result and its limits. Branch `feature/application-aware-backup`. Everything below was verified against the source
code at commit `6530d4a`, not against the documentation. Where the two disagree this is stated.

## 1. Architecture as implemented

| Area | Finding (file) |
|---|---|
| Backend | Python, FastAPI API (`api/`), SQLAlchemy 2 + SQLite metadata DB (`core/db.py`), Alembic migrations `0001`-`0007` (`backend/migrations/versions`). Three processes: API, worker (`worker/runner.py`), scheduler (`scheduler/service.py`). |
| Frontend | React + TypeScript + Vite SPA, shadcn-style components, `features/sources/SourceWizard.tsx` is the source wizard; `pages/JobDetailPage.tsx` shows a job. |
| Source model | One `SourceConfig` pydantic model (`core/config.py`) stored as JSON in `sources.config` with immutable `source_revisions`. A source may contain `postgresql`, `directories`, `docker`. `SourceConfig._chk` rejects a source with none of the three. |
| Job model | `jobs` table is the durable queue. `kind` selects `execute_backup` (`backup`) or a function in `worker/kinds.py::KINDS`. States are a fixed tuple (`models/entities.py::ACTIVE_STATES`). A **partial unique index** `uq_one_active_job_per_source` is built from that tuple, so adding job states needs an index migration. |
| Pipeline | `backup/pipeline.py::execute_backup` runs the stages preflight, prepare, database, docker, file transfer, expectations, checksum, archive, restore test, commit sequentially in one function, in one worker thread, in one process. State is only a progress label (`ctx.set_state`). Nothing is persisted that would let a later attempt skip a finished stage. |
| SSH | `providers/ssh/client.py`: OpenSSH subprocess, `StrictHostKeyChecking=yes`, argv quoted with `shlex`. Every command is a synchronous foreground SSH session. `ServerAliveInterval=15`, `ServerAliveCountMax=4`, so a dead link kills the session after ~60 s. |
| Subprocess | `providers/proc.py::run`: argv only, timeout, cancel via process-group SIGTERM/SIGKILL. |
| Transfer | `providers/rsync/runner.py`: `pull_files` (exact file list from the per-job remote dir, `--partial --partial-dir`), `sync` (directory mirror), `list_files`. |
| Docker | `providers/docker/remote.py`: `docker inspect`, `docker run --rm --pull never --network none -v vol:/v:ro <helper> tar -cf - .` redirected to a remote file, `docker pause/stop/start`. Bind mounts become rsync directory resources. |
| Restic / storage | `storage/restic.py`, `backup/pipeline.py::stage_commit`: the whole verified job directory is committed to a per-source restic repo, then a signed manifest is published by atomic rename (`storage/layout.py::atomic_publish`). |
| Offsite | `services/offsite.py`, `storage/s3.py`: separate replication queue (`replication_jobs`) created by `enqueue_snapshot` after a local snapshot exists. The offsite copy is AES-GCM artifacts + signed completion markers, **not** a restic repo (verified in code and consistent with `docs/OFFSITE_STORAGE.md`). A replication failure never touches the local snapshot (`worker/runner.py::_replication_loop`). |
| Retention | `services/retention.py` + `storage/retention.py`: GFS plan, keeps pinned and last-good, protects snapshots with pending replication, `forget` + `prune`. |
| Verification | SHA-256 source vs destination, `tar -tf` for docker archives (`_verify_docker_artifact`), pg_restore listing, restore test into `restore-db`. There is **no** restore test for docker volumes (code and docs agree). |
| Secrets | SSH key / known_hosts / pg password are stored as `0600` files under `data/secrets/<source-id>/` (`services/sources.py::write_secret`). **They are not encrypted at rest** by the application (they rely on file permissions and the data volume). The specification says "reuse encrypted SSH credentials": the existing mechanism is protected files, not encryption. Restic repositories and offsite objects are encrypted. |
| AuthZ | `security/auth.py`: roles viewer < operator < admin, cookie sessions, CSRF header, `auth.audit` writes `audit_log`. Source create/update/delete are admin only; run/test are operator. |
| Notifications | `monitoring/notify.py`: fixed `EVENTS` dict, per-event enable policy, de-duplication by `dedup_key`, email / Telegram / webhook. |
| Hooks | Only the consistency hooks (`consistency.freeze_command` etc., absolute-path argv lists, set by an admin). There is no general lifecycle hook mechanism. |
| Logging | `job_events` table (SSE with replay), `core/logging.py::redact`. |

## 2. Why live Docker backups restart or repeat (root cause)

The reported symptom is large live-volume backups that start again from the beginning. The code shows five separate
causes; none of them is a retry of a *stage*, because stages do not exist as retryable units.

1. **Every transient failure restarts the whole job.** `Worker._finish_transient` moves the job to `RETRYING` and
   `claim_next` hands it out again; `execute_backup` then runs from `stage_preflight`. `make_remote_dir`
   (`providers/ssh/ops.py`) does `rm -rf` of the remote job directory first, so already-produced remote artifacts
   are destroyed. `_cleanup_remote` additionally removes the remote directory in a `finally` even when the job is
   about to be retried.
2. **A volume archive that takes longer than `volume_timeout_seconds` (default 3600 s) is classified as transient.**
   `SSHClient.exec_shell` sets `transient = ... or res.timed_out`. A multi-GB GitLab volume that needs 70 minutes
   therefore times out, is retried from scratch, times out again, and repeats until `retry_attempts` (3) is
   exhausted. This is the main "repeated backup" loop.
3. **SSH is the only carrier of the remote process.** `tar_volume` is one foreground `ssh ... docker run ... tar`.
   If the connection drops (`ServerAliveCountMax` x `ServerAliveInterval`, ~60 s), the remote shell is hung up and
   the work is lost. Nothing records a remote PID or exit code, so a retry cannot tell "still running" from "dead".
4. **Worker loss and graceful shutdown also restart from stage 1.** `recover_stale` re-queues a job whose lease
   expired; `_finish_cancelled` with `stop` set re-queues it too. There are no checkpoints, so the resume is a full
   re-run. For rsync directories this is cheap (persistent mirror), for `tar` volumes and dumps it is not.
5. **Live files.**
   * `tar` of a live volume can exit 1 ("file changed as we read it") although the archive was written. Exit 1 is a
     non-transient `CommandError`. For volumes discovered from a container (`include_volumes`) the resource is
     `required=False`, so the failure becomes a **warning and the volume is silently skipped**. For explicitly listed
     volumes it fails the job permanently. Neither outcome is a retry.
   * Bind-mount directories are synced with rsync and re-checked for instability: `_sync_directory` repeats
     `list_files` + `rsync` + remote `sha256sum` of **every** file up to `max_unstable_retries + 1` (default 3) times.
     On a large, constantly written GitLab data directory that is three full remote hashing passes and still ends with
     unstable files. rsync exit 23 (permission denied on files owned by the container user) is not accepted
     (`0` and `24` only), so those directories fail as optional resources.

Not a cause: rsync exit codes 24/23 do not requeue the job; `INTERRUPTED` is only produced by `recover_stale`.
Job-level retry is therefore the only retry, and it is coarse.

Conclusion: generating a GitLab backup safely requires (a) a remote process that survives SSH loss and can be
reconciled, (b) persisted stage checkpoints, (c) not treating completed immutable artifacts like live files, and
(d) not asking `tar` to archive live PostgreSQL/Gitaly files at all.

## 3. Constraints that shape the design

* **Reuse the job queue and the one-active-job-per-source index.** New job states would require recreating
  `uq_one_active_job_per_source`. The design keeps `jobs.kind = "backup"` and the existing coarse states
  (`PREFLIGHT`, `SOURCE_PREPARATION`, `FILE_TRANSFER`, ...), and stores fine-grained, resumable stage state in a new
  additive table instead. The existing per-source concurrency guarantee therefore also gives the per-application
  lock inside Backup Center. A second, remote-side lock (`flock` in the remote execution directory) protects
  against another Backup Center instance or a manual `gitlab-backup`.
* **Reuse `Snapshot`/`SnapshotFile`/restic/manifest/retention/offsite unchanged.** A GitLab run publishes an ordinary
  snapshot whose payload contains `gitlab/<execution-id>/...`. Retention, last-known-good protection, replication and
  the inventory pages then work without changes. New data is additive: `snapshots.application` (JSON) and
  `snapshots.consistency_class` / `verification_class` columns, defaulting to `UNKNOWN` / `NOT_VERIFIED` for the
  existing rows, which are never rewritten.
* **`SourceConfig` gains an optional `application` section** (`application.type = "gitlab"`). A source with only an
  application section becomes valid. Existing stored configs validate unchanged because the field is optional and
  `extra="forbid"` still applies to everything else.
* **No new SSH client, scheduler, storage engine or queue.** Remote work uses `SSHClient`, transfers use
  `rsync.pull_files`, storage uses `stage_commit`'s restic path.
* **Staging area.** `settings.staging_dir/<source>/<job_id>` is per job and is deleted on cancel and moved to
  quarantine on integrity failure. For resume across *job attempts of the same job* it is kept (the job id is stable
  across `RETRYING`/`INTERRUPTED`). A new manual/scheduled run gets a new execution.
* **GitLab-specific facts used** (verify against the installed version during implementation and E2E):
  `gitlab-backup create BACKUP=<name>` writes `<name>_gitlab_backup.tar` into the configured backup path; `CRON=1`
  silences progress output; `STRATEGY=copy` avoids "file changed as we read it" at the cost of temporary space;
  `/etc/gitlab/gitlab.rb` and `/etc/gitlab/gitlab-secrets.json` are **not** part of the archive; a restore needs the
  same GitLab version and edition. A live native backup is not an atomic snapshot across PostgreSQL, Gitaly,
  uploads and object storage.

## 4. Implementation plan (milestones)

Each milestone ends with the backend test suite, `ruff` and `mypy` passing.

1. **Foundation (M1).** Migration `0008` (additive): `application_executions` (execution id, job id, provider,
   stage table as JSON, remote handle, artifact records, lock owner) and the new `snapshots` columns. Provider
   contract + registry (`providers/application/`). `SourceConfig.application`. Stage engine with checkpoints and
   per-stage retry/backoff/timeout, classified errors.
2. **GitLab native (M2).** Discovery (read-only), preflight (blocking vs warning), detached remote execution
   (`nohup`/`setsid` wrapper that writes `pid`, `exit`, `log` files in a private remote directory and holds a
   `flock`), artifact identification via `BACKUP=<execution-id>`, configuration capture, manifest.
3. **Reliability (M3).** Reconciliation after SSH loss / worker restart, no duplicate generation, stale-lock
   recovery, resumable transfer (`rsync --partial`), safe remote cleanup only after durable storage.
4. **Storage and verification (M4).** Wire into `stage_commit`, level 1 and level 2 verification, consistency /
   verification classes in manifest and DB, replication failure surfaced separately (already independent).
5. **UI and monitoring (M5).** Wizard step, execution timeline from the persisted stages, application dashboard,
   notification events.
6. **Restore validation and release (M6).** Optional isolated restore test (level 3), E2E tests against a disposable
   GitLab, docs, upgrade and rollback procedure, final report.

## 5. Known conflicts between the specification and the current architecture

* "Reuse encrypted SSH credentials": credentials are `0600` files, not encrypted. They will be reused as is and the
  limitation is documented; encrypting them is out of scope for this feature.
* "Encrypt sensitive backup artifacts at rest": satisfied by restic (default storage mode). In `filesystem` storage
  mode nothing is encrypted; GitLab sources will refuse to store `gitlab-secrets.json` in that mode unless the
  administrator explicitly accepts it.
* "Resumable transfers": rsync `--partial-dir` gives resumable transfers over SSH. A restic commit is atomic and is
  not resumable; the commit stage is therefore re-runnable and idempotent instead (it already detects an existing
  published directory).
* Restic deduplication of a GitLab `tar` is poor when the tar changes between runs (shifted content). No efficiency
  claim will be made; this will be documented and measured rather than assumed.
* Level 3 (full isolated GitLab restore) needs a GitLab container, several GB of RAM and disk, and a Docker host the
  backup server may use. It will be optional and reported as "not performed" otherwise.

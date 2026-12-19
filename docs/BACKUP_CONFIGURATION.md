# Backup configuration

A **source** describes one production server: how to reach it, which PostgreSQL databases and directories to back up, when, how to verify, and how long to keep snapshots. Sources are created in the UI (Sources, Add source), through the API, or seeded from YAML (`config/backup.yaml`, imported by the `init` service and by `backup-center config import`).

The schema is defined in `backend/src/backup_center/core/config.py`. Unknown keys are rejected everywhere (`extra="forbid"`), so a typo fails validation instead of being ignored. Strings are whitespace-trimmed.

```bash
docker compose exec worker backup-center config validate            # BC_CONFIG_FILE (/app/config/backup.yaml)
docker compose exec worker backup-center config validate /app/config/backup.yaml
docker compose exec worker backup-center config import               # new ids only
docker compose exec worker backup-center config import --overwrite   # update existing sources (new revision)
```

## 1. Complete example

```yaml
version: 1                     # only 1 is accepted
sources:
  - id: production-01
    name: Main Production Server
    enabled: true
    ssh:
      host: production.example.com
      port: 22
      username: backup-reader
      private_key_path: /run/secrets/sources/production_ssh_key
      known_hosts_path: /run/secrets/sources/known_hosts
      strict_host_key_checking: true
      connect_timeout: 30
      remote_tmp_dir: /var/tmp
    postgresql:
      mode: host
      host: localhost
      port: 5432
      username: backup_user
      password_file: /run/secrets/sources/postgres_password
      format: custom
      compression: 6
      backup_globals: true
      globals_role_passwords: false
      nice: 10
      databases:
        - { name: bookdb,     required: true, required_tables: [public.books], min_row_counts: { public.books: 3000 } }
        - { name: bookdb_new, required: true }
    directories:
      - { name: media,            remote_path: /var/www/application/media/, symlinks: preserve_safe, excludes: ["*.tmp", "cache/"] }
      - { name: existing-backups, remote_path: /var/backups/application/ }
    schedule:     { enabled: true, times: ["03:00"], timezone: Asia/Tehran, misfire_policy: run_once }
    verification: { checksum: sha256, verify_file_count: true, verify_file_size: true, verify_archives: true, database_restore_test: true, max_unstable_retries: 2, fail_on_unstable: false }
    retention:    { daily: 14, weekly: 8, monthly: 12, yearly: 2 }
    consistency:  { mode: best_effort }
```

## 2. Reference

### Source

| Field | Type | Default | Validation / meaning |
| --- | --- | --- | --- |
| `id` | string | required | `^[a-z0-9][a-z0-9_-]{0,62}$`; used in paths (`repositories/<id>`, `verified/<id>/...`) and cannot be changed later |
| `name` | string | required | display name |
| `enabled` | bool | `true` | disabled sources are skipped by the scheduler and by `run` without `--source` |
| `ssh` | object | required | below |
| `postgresql` | object | none | optional |
| `directories` | list | `[]` | optional |
| `docker` | object | none | optional: Docker volumes, bind mounts and configuration (see below) |
| `application` | object | none | optional: application-aware backup, currently GitLab. **Exclusive**: a source with `application` cannot also have `postgresql`, `directories` or `docker`. See [APPLICATION_AWARE_BACKUP.md](APPLICATION_AWARE_BACKUP.md) |
| `schedule`, `verification`, `retention`, `consistency` | objects | defaults below | |

At least one of `postgresql`, a directory, a `docker` section or an `application` section is required. Directory names must be unique. Every `media_references[].directory` must name a directory of the same source.

### `ssh`

| Field | Type | Default | Validation / meaning |
| --- | --- | --- | --- |
| `host` | string | required | letters, digits, `.`, `:`, `-`; must not start with `-` |
| `port` | int | `22` | 1-65535 |
| `username` | string | required | `^[A-Za-z_][A-Za-z0-9_.@-]{0,63}$` |
| `private_key_path` | string | required | path inside the container; unencrypted key. For sources created through the API it must be under `/run/secrets/sources` or `data/secrets`, or uploaded |
| `known_hosts_path` | string | required | same rules; must contain the host's key ([SSH_SETUP.md](SSH_SETUP.md#5-host-key-trust-known_hosts)) |
| `strict_host_key_checking` | bool | `true` | `false` is rejected |
| `connect_timeout` | int | `30` | 1-600 seconds (`ConnectTimeout`) |
| `remote_tmp_dir` | string | `/var/tmp` | absolute path, no `..`; per-job directory `bc-<job-id>` is created below it (mode 700) and removed at the end. Only `[A-Za-z0-9_./-]` is accepted by the cleanup routine, so avoid spaces. |

### `postgresql`

| Field | Type | Default | Validation / meaning |
| --- | --- | --- | --- |
| `mode` | `host`/`docker`/`tunnel` | `host` | [POSTGRESQL_SETUP.md](POSTGRESQL_SETUP.md#4-modes) |
| `host` | string | `localhost` | as seen from the production host (tunnel: reachable from it); no unix-socket paths |
| `port` | int | `5432` | 1-65535 |
| `username` | string | required | same pattern as ssh username |
| `password_file` | string | none | file on the backup server; sent over SSH stdin, never in argv |
| `format` | `custom` | `custom` | only `custom` exists |
| `compression` | int | `6` | 0-9 (`pg_dump --compress`) |
| `backup_globals` | bool | `true` | add `pg_dumpall --globals-only` |
| `globals_role_passwords` | bool | `false` | `true` includes role password hashes and requires a superuser |
| `docker_container` | string | none | required when `mode: docker`; `^[A-Za-z0-9][A-Za-z0-9_.-]*$` |

| `nice` | int | `10` | 0-19; applied with `nice -n` (and `ionice -c2 -n7` if available) in host and docker modes |
| `databases` | list | required | names unique |

### `postgresql.databases[]`

| Field | Type | Default | Validation / meaning |
| --- | --- | --- | --- |
| `name` | string | required | `^[A-Za-z0-9_][A-Za-z0-9_.-]{0,62}$` |
| `enabled` | bool | `true` | |
| `required` | bool | `true` | a failed required database fails the job; optional ones only warn |
| `required_schemas` | list of strings | `[]` | schemas that must exist after restore |
| `required_tables` | list | `[]` | `schema.table`, or `table` meaning `public.table` |
| `required_extensions` | list | `[]` | extensions that must be installed in the restored database |
| `min_row_counts` | map | `{}` | `table: minimum` (`count(*) >= minimum`); a missing table fails the check |
| `queries` | list | `[]` | see below |
| `media_references` | list | `[]` | see below |

Application-level checks run in the restore test on the **restored copy**, inside a read-only transaction with `statement_timeout = 120s`. They count as level 5 ("Application") in [INTEGRITY_VERIFICATION.md](INTEGRITY_VERIFICATION.md). If none is configured the `application` column is `not_tested`.

**`queries[]`**: `name`; `sql` must be a single `SELECT` or `WITH` statement (no inner `;`, a trailing `;` is stripped); optional `min_rows` (number of result rows must be at least this) and `equals` (first column of first row, compared as text). With neither, the check passes if the query runs without error.

```yaml
queries:
  - { name: every book has an author, sql: "select count(*) from books b left join authors a on a.id=b.author_id where a.id is null", equals: "0" }
  - { name: has recent reviews,       sql: "select 1 from reviews where created_at > now() - interval '7 days' limit 1", min_rows: 1 }
```

**`media_references[]`**: verifies that file paths stored in the database exist in a synced directory of the same snapshot.

| Field | Default | Meaning |
| --- | --- | --- |
| `name` | required | label |
| `query` | required | single `SELECT`/`WITH` returning the relative path in the first column; the code appends ` limit <sample_limit>`, so do not put your own `LIMIT` in it |
| `directory` | required | name of a configured directory resource |
| `strip_prefix` | `""` | removed from the start of each value, then leading `/` is stripped |
| `max_missing_ratio` | `0.0` | 0-1; the check fails if `missing / checked` is larger |
| `sample_limit` | `10000` | 1-1,000,000 rows checked |

Paths are resolved with traversal and symlink-escape protection; an unsafe path counts as missing.

### `directories[]`

| Field | Type | Default | Validation / meaning |
| --- | --- | --- | --- |
| `name` | string | required | `^[A-Za-z0-9][A-Za-z0-9_.-]{0,62}$`; `databases` is reserved. It becomes the top-level directory name inside snapshots. |
| `remote_path` | string | required | absolute, no `..`, not `/`; a trailing `/` is enforced (contents are synced) |
| `required` | bool | `true` | a failed optional directory only warns |
| `incremental` | bool | `true` | `false` deletes the local mirror before each sync (full re-download every run) |
| `excludes` | list | `[]` | rsync `--exclude` patterns (must not start with `-`, no newline/NUL); also applied to the source inventory so excluded files are not "missing" |
| `symlinks` | `skip`/`preserve_safe` | `skip` | see below (`copy_safe` was removed; a stored/imported `copy_safe` is read as `skip`) |
| `bandwidth_limit_kbps` | int | none | >= 1; rsync `--bwlimit` (KiB/s) |
| `timeout_seconds` | int | `600` | >= 10; rsync `--timeout` (I/O idle timeout; the listing step allows 4x) |
| `verify_archives` | bool | `true` | structural check of archives found inside this directory |
| `expectations` | object | all checks off | completeness checks, see below |

**Completeness checks (`expectations`).** A backup can be byte-perfect and still incomplete (an unmounted volume, a wrong exclude, a cleaned-out directory). After the transfer, each directory is compared with these expectations and with the previous snapshot. Nothing is ever deleted by this check.

| Field | Default | Meaning |
| --- | --- | --- |
| `min_files`, `min_bytes` | none | fewer files / bytes than this is a finding |
| `required_paths` | `[]` | paths relative to the directory that must exist (a directory matches everything below it) |
| `max_shrink_percent` | none | 1-100; fewer files **or** bytes than the previous snapshot by more than this is a finding |
| `allow_empty` | `false` | an empty directory is expected. Without it, 0 files when the previous snapshot had files is always a finding, and an empty first run is a note |
| `action` | `warn` | `warn`: the job ends `COMPLETED_WITH_WARNINGS` and the snapshot is flagged `suspect`. `fail`: the backup is quarantined and not published |

The snapshot page (Summary, Contents) shows each directory's observed file count and size next to the previous snapshot's and the checks currently configured, and lists the stored findings. Note that the expectations shown are the *current* configuration, which may differ from the one in force when the snapshot was taken; the findings are what was recorded at backup time.

A `suspect` snapshot is never counted by retention: it cannot become the "last known-good" and it cannot make older clean snapshots expire, so a bad run never causes good history to be pruned. Once a clean snapshot exists after it, the suspect one ages out like any other. The findings are stored in the snapshot `verification.expectations` and in the job warnings. Existing sources are unaffected until they have a previous snapshot with files and then transfer none.

**Symlink policies** (rsync flags in `providers/rsync/runner.py`):

| Policy | rsync flags | Behaviour |
| --- | --- | --- |
| `skip` | none | symlinks are not transferred |
| `preserve_safe` | `--links --safe-links` | symlinks are kept as links; links whose target is outside the transferred tree are ignored |

After transfer, any symlink in the mirror that resolves outside the directory fails the integrity check (job `QUARANTINED`). Symlinks and special files are not counted in inventories or checksums.

The former `postgresql.sequential` and `directories[].symlinks: copy_safe` options were removed. Configuration already stored in the database or imported from older YAML is upgraded automatically (`sequential` is dropped, `copy_safe` becomes `skip`); new input through the API is validated strictly, so remove them from YAML you keep under version control.

`rsync` is run with `-rtD --perms --times --partial --delete-delay --no-owner --no-group --protect-args`. `--delete-delay` only deletes from the local mirror; production is read-only. Ownership is not preserved (files are owned by `BC_UID` in the backup).

### `docker`

Optional. Backs up Docker workloads on the production host over the same SSH connection. A source may contain only a `docker` section.

| Field | Default | Meaning |
|---|---|---|
| `containers` | `[]` | Containers inspected with `docker inspect`; their named volumes, bind mounts and configuration are discovered. |
| `volumes` | `[]` | Extra named volumes to archive. |
| `include_volumes` | `true` | Archive the named volumes mounted by `containers`. |
| `include_bind_mounts` | `true` | Sync host directories bind-mounted into `containers` as directory resources named `bind-<container>-<dir>` (optional resources). Sockets, `/proc`, `/sys`, `/dev`, `/run` and single-file mounts are skipped. |
| `exclude_bind_paths` | `[]` | Host paths never backed up, including sub-paths. |
| `include_config` | `true` | Save `docker inspect` output (`docker/containers-inspect.json`). |
| `compose_files` | `[]` | Absolute host paths of compose/env files, archived as `docker/compose-files.tar`. |
| `helper_image` | `alpine` | Image used to `tar` a volume (read-only mount, no network). It must already exist on the host; it is never pulled. |
| `consistency` | `none` | `pause` or `stop` the listed `containers` while data is copied. They are always unpaused/restarted afterwards, including on failure. `none` is a live, crash-consistent copy. |
| `volume_timeout_seconds` | `3600` | Time limit per volume archive. |

Each volume is archived to `docker/volume-<name>.tar`, checksummed on the host, transferred, re-checksummed and listed with `tar -tf`. The SSH user must be able to use Docker, which is root-equivalent on that host ([SECURITY.md](SECURITY.md)). Volume archives are structurally verified but there is no automatic restore test; see [RESTORE_GUIDE.md](RESTORE_GUIDE.md#docker-volumes-and-configuration).

```yaml
docker:
  containers: [web, db]
  volumes: [uploads]
  compose_files: [/srv/app/docker-compose.yml, /srv/app/.env]
  exclude_bind_paths: [/srv/app/secrets]
  consistency: pause
```

### `application` (GitLab)

Backs GitLab up with its own tool (`gitlab-backup create`) while it keeps running. Every field, the stages, retry and resume behaviour, consistency and verification classes, hooks and restore verification are explained in [APPLICATION_AWARE_BACKUP.md](APPLICATION_AWARE_BACKUP.md#3-field-reference). Minimal examples:

```yaml
sources:
  - id: gitlab-prod
    name: GitLab production
    ssh: {host: 203.0.113.20, username: backup-reader, private_key_path: /run/secrets/sources/gitlab_key, known_hosts_path: /run/secrets/sources/gitlab_known_hosts}
    application:
      type: gitlab
      deployment: docker            # docker | docker-compose
      container: gitlab             # deployment: docker
      backup_path: /var/opt/gitlab/backups   # inside the container
      strategy: copy                # default | copy (copy avoids "file changed as we read it", needs temporary space)
      skip: []                      # SKIP= components: db uploads builds artifacts lfs terraform_state registry pages repositories packages ci_secure_files external_diffs
      extra_files: [/opt/gitlab/docker-compose.yml, /opt/gitlab/.env]
      consistency: none             # none = GitLab stays online | quiesce_workers = explicit maintenance window
    schedule: {times: ["03:00"], timezone: Asia/Tehran}
    retention: {daily: 3, weekly: 0, monthly: 0, yearly: 0}
    objectives: {rpo_hours: 30}
```

```yaml
    application:                    # Docker Compose variant
      type: gitlab
      deployment: docker-compose
      compose_file: /opt/gitlab/docker-compose.yml
      compose_service: gitlab
```

| Field | Default | Meaning |
| --- | --- | --- |
| `deployment` | `docker` | `docker` or `docker-compose` |
| `container` / `compose_file` + `compose_service` (+ `compose_project`, `compose_project_directory`) | none | how to reach the GitLab container; validated names and absolute paths |
| `backup_path` | `/var/opt/gitlab/backups` | backup directory **inside the container** |
| `config_path` | `/etc/gitlab` | configuration directory inside the container |
| `strategy` | `default` | `copy` = `STRATEGY=copy` |
| `skip` | `[]` | components excluded from the native backup |
| `include_config`, `extra_files` | `true`, `[]` | capture `gitlab.rb`, `gitlab-secrets.json`, certificates, SSH host keys and extra host files |
| `consistency` | `none` | `none` or `quiesce_workers` |
| `remove_remote_artifact` | `true` | remove the archive from GitLab's backup directory after durable storage |
| `backup_timeout_seconds`, `transfer_timeout_seconds` | 21600 | stage time limits |
| `stage_retry_attempts`, `stage_retry_base_seconds` | 3, 30 | in-run retries of transient failures, exponential backoff |
| `acknowledged_dependencies` | `[]` | external dependencies protected elsewhere |
| `capture_inventory` | `true` | record row counts / sample project paths for restore validation |
| `hooks` | `{}` | lifecycle commands, see [APPLICATION_AWARE_BACKUP.md](APPLICATION_AWARE_BACKUP.md#9-hooks) |
| `restore_verification` | none | optional isolated restore test on another host |

### `schedule`

| Field | Default | Validation / meaning |
| --- | --- | --- |
| `enabled` | `true` | |
| `times` | `[BACKUP_SCHEDULE]` (`["03:00"]`) | 1–24 daily `HH:MM` local times, e.g. `["03:00", "15:00"]` for two backups a day. Normalised, de-duplicated and sorted. The legacy single `time: "03:00"` key is still accepted and read as `times: ["03:00"]`; setting both is an error |
| `timezone` | `APP_TIMEZONE` (`Asia/Tehran`) | IANA zone name |
| `misfire_policy` | `run_once` | `run_once` or `skip` |

### `objectives`

| Field | Default | Meaning |
| --- | --- | --- |
| `rpo_hours` | `FRESHNESS_HOURS` (30) | maximum acceptable age of the newest verified backup. Older marks the source `at_risk` and raises `missing_backup`. Also sets the offsite limit: an offsite copy older than twice the largest `rpo_hours` among the assigned sources raises `offsite_stale` (a new repository gets that long for its first copy) |
| `rto_minutes` | none | longest acceptable restore time. Compared with the duration of the latest passed restore test; the dashboard shows observed vs target |

The dashboard also shows the latest **offsite recovery drill**. Every offsite `RECOVER` job (scheduled every 30 days per repository, or started manually) records a `recovery_drill` verification with outcome, duration and databases restored. A failed latest drill marks the source `at_risk` until a later drill passes.

### `verification`

| Field | Default | Meaning |
| --- | --- | --- |
| `checksum` | `sha256` | only value |
| `verify_file_count` | `true` | compare the set of files between source inventory and mirror (missing/unexpected) |
| `verify_file_size` | `true` | compare sizes |
| `verify_archives` | `true` | run archive structure checks (database dumps and archives inside directories) |
| `database_restore_test` | `true` | restore each dump into `restore-db` (also requires `RESTORE_TEST_ENABLED=true`) |
| `max_unstable_retries` | `2` | 0-10; how many times a directory is re-synced when files changed during the transfer |
| `fail_on_unstable` | `false` | `true`: files still changing after the retries make the job `QUARANTINED` (`unstable_files`) instead of a warning |

SHA-256 verification of dumps and files and the manifest are always on; there is no switch.

### `retention`

`hourly` 0 (off), `daily` 14, `weekly` 8, `monthly` 12, `yearly` 2 by default (each >= 0; the defaults follow `BACKUP_RETENTION_DAILY/WEEKLY/MONTHLY/YEARLY`). `hourly: N` keeps the newest snapshot of each of the last N hours that have one, so a source backed up several times a day (`schedule.times`) keeps its intraday points; the other rules then apply on top. Semantics: [OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md#retention).

### `consistency`

See the next section. Fields: `mode` (`best_effort` default, `write_freeze`, `filesystem_snapshot`) and four argv lists `freeze_command`, `unfreeze_command`, `snapshot_command`, `snapshot_release_command`.

## 3. Consistency modes and hooks

What Backup Center can and cannot guarantee depends on the mode. The exact sentence for the chosen mode is stored in `manifest.json` (`consistency_guarantees`) and in `backup-report.json` (`consistency.guarantees`), and shown on the snapshot page:

| Mode | Text recorded in every report |
| --- | --- |
| `best_effort` | "Best-effort live copy: databases are dumped with pg_dump (each database is internally consistent but the databases are dumped one after another, so they are NOT mutually consistent), and files are copied while the application may still write to them. Files that changed during the copy are flagged as unstable and are not reported as verified." |
| `write_freeze` | "Application writes were frozen by the administrator-configured hook for the duration of the dump and transfer window (released as soon as all data was captured). The success of the hook is trusted, not verified by Backup Center." |
| `filesystem_snapshot` | "An administrator-configured snapshot hook was executed before the transfer. File consistency depends on that hook; databases are still dumped with pg_dump (not mutually consistent across databases)." |

Hooks:

```yaml
consistency:
  mode: write_freeze
  freeze_command:   ["/usr/local/bin/app-maintenance", "on"]
  unfreeze_command: ["/usr/local/bin/app-maintenance", "off"]

# or
consistency:
  mode: filesystem_snapshot
  snapshot_command:         ["/usr/local/bin/make-snapshot"]
  snapshot_release_command: ["/usr/local/bin/drop-snapshot"]
```

Rules and behaviour (from the code):

* Each hook is an argv list; the first element must be an absolute path. It is executed on the production host through SSH as the SSH user, quoted, without a shell.
* `write_freeze` requires both `freeze_command` and `unfreeze_command`; `filesystem_snapshot` requires `snapshot_command`.
* The freeze hook runs at the start of `SOURCE_PREPARATION` (timeout 300 s); the snapshot hook likewise (timeout 600 s). A failing freeze or snapshot hook fails the job.
* `unfreeze_command` (and `snapshot_release_command`) run as soon as all data has been captured, i.e. right after `FILE_TRANSFER` and before checksum, archive and restore-test stages, so writes are frozen only for the dump and transfer window (timeout 120 s). They are also run from the failure/cancel path. The job is marked frozen *before* the freeze command runs, so a half-applied freeze is still undone. A failing unfreeze hook is logged as an error and adds a job warning ("production writes may still be frozen - check immediately").
* `filesystem_snapshot` only runs your command. Backup Center does not redirect `remote_path` into a snapshot: your hook must make the snapshot appear at the configured path (for example by mounting it there) or you should configure `remote_path` to the snapshot mount point.
* Hooks are trusted, not verified. The report states that the hook ran, not that it achieved consistency.
* Only an administrator can set hooks (source create/update requires the `admin` role), and a hook is arbitrary code execution on the production host as the SSH user. Hold the admin role accordingly.
* Databases are always dumped one after another. Only `write_freeze` (with a correct hook) makes `bookdb` and `bookdb_new` mutually consistent.

### Unstable files (best effort)

For each directory the pipeline lists the source (`rsync --list-only`), syncs, lists again, hashes on the source, and lists a third time. A file whose size or mtime differs between these listings is *unstable*. The directory is re-synced up to `max_unstable_retries` times. Files still unstable afterwards are copied but not marked verified (`verified: false`, `unstable: true` in the manifest), the directory's SHA-256 status becomes `warning`, and the job ends `COMPLETED_WITH_WARNINGS`; with `fail_on_unstable: true` the job is quarantined instead. Files that vanish during transfer (rsync exit 24) are tolerated and handled by this logic.

## 4. Daily scheduling

* Each source has its own `schedule` (one or more times of day + timezone, e.g. `times: ["03:00", "15:00"]` for two backups a day). The scheduler computes the next run, the earliest upcoming time in the list, in that timezone (DST-aware: a non-existent local time resolves to the next valid instant; an ambiguous time uses the first occurrence) and stores it as `next_run_at` in the database, so it survives restarts.
* On a new source, or after the source configuration changes (any edit creates a new revision), `next_run_at` is recomputed as the next occurrence strictly in the future. A new source therefore does not run until its next scheduled time; run it manually first.
* The scheduler loop ticks every 10 seconds. Only one scheduler is active: it holds a lease named `scheduler` (45 s) in the database; other instances stay idle and take over when it expires (leader lock).
* When `next_run_at` is reached a job is enqueued with trigger `scheduled` and `schedule_key = <source>:<due-time>` (unique per time slot, so a double tick cannot enqueue twice and two times on one day never collide). `next_run_at` immediately advances to the next future occurrence, which may be a later time on the same day.
* **Misfire policy.** If the scheduler was down and finds a run overdue by more than `BC_MISFIRE_GRACE_SECONDS` (6 h): `run_once` enqueues exactly one catch-up job (marked `misfire: true`), `skip` enqueues nothing. Either way there is never a backlog of missed runs: after downtime, several overdue times of one source collapse into a single catch-up job. Overdue by less than the grace period runs normally.
* If the source already has an active job when a run is due: a **backup** already active or queued means the scheduled run is skipped and logged; a **maintenance** job (repository check, retention, verify, export, restore test) holding the source defers the backup, which is retried on every scheduler tick (10 s) until the maintenance job ends or the misfire grace period (6 h) is exceeded, after which the misfire policy applies.
* Retention runs after a **scheduled** backup completes successfully (with several times per day, after each of them; the daily/weekly/monthly/yearly policy keeps the newest point per period); manual and CLI backups do not trigger it. The scheduler also enqueues an hourly connection test per idle source and periodic repository checks ([OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md#scheduled-maintenance)).
* The global variables `BACKUP_SCHEDULE`, `APP_TIMEZONE` and `BACKUP_RETENTION_*` in `.env` are the defaults for any source (YAML or API) that omits `schedule.times`, `schedule.timezone` or `retention.*`. Explicit values in the source win. The Settings "defaults" form is stored for UI prefill only; it is not applied server-side.

## 5. Running a backup manually

### UI

Sources, "Run backup" (operator or admin). Progress, logs and stages are live on the job page (Backup Jobs). A second run for the same source is rejected with 409 while one is active.

### CLI

Inside the worker container (it has the same mounts and secrets as the job runner):

```bash
docker compose exec worker backup-center --help
```

| Command | Options | Purpose |
| --- | --- | --- |
| `run` | `--source ID` (default: all enabled), `--wait/--no-wait` (default wait), `--inline`, `--timeout SECONDS` (default 21600) | enqueue backup(s) and follow the log. `--inline` also runs the claimed job in the CLI process |
| `status` | | per source: last verified age, last restore-test status, next run, active state; component heartbeats |
| `preflight` | `--source ID`, `--local-only` | storage/tools/restore-db checks, and SSH/database/directory checks per source |
| `jobs list` | `--limit N` (20), `--state STATE`, `--source ID` | recent jobs |
| `jobs show JOB_ID` | | JSON: state, error, warnings, result, stage durations |
| `snapshots list` | `--source ID`, `--limit N` (30) | non-expired snapshots |
| `verify` | `--latest`, `--snapshot ID`, `--source ID`, `--wait/--no-wait`, `--inline` | re-hash a snapshot against its signed manifest |
| `restore-test` | same as `verify` | restore the snapshot's databases into `restore-db` and validate |
| `repository check` | `--source ID`, `--level metadata\|sampled\|full` (default metadata), `--wait/--no-wait`, `--inline` | repository integrity check |
| `retention` | exactly one of `--dry-run` / `--apply`; `--source ID`, `--wait/--no-wait`, `--inline` | preview or apply retention |
| `config validate [FILE]` | | validate YAML (default `BC_CONFIG_FILE`) |
| `config import [FILE]` | `--overwrite` | import sources into the database |
| `admin create-user USERNAME` | `--role viewer\|operator\|admin` (default admin), `--password` (prompted) | create a user (password >= 12 chars; no forced change) |
| `admin init` | | what the `init` service runs (fails with `storage not ready` if markers are missing) |
| `admin rebuild-index` | | rebuild the `snapshots`/`snapshot_files` rows from the signed manifests under `verified/` (idempotent; manifests with an invalid or missing signature are rejected and make the exit code 1); see [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#5-the-metadata-database) |
| `admin clear-alerts` | | delete the notification de-duplication state so alerts notify again if their condition persists |
| `healthcheck worker\|scheduler` | `--max-age SECONDS` (120) | container health probe |
| `worker`, `scheduler`, `serve [--host --port]` | | service entry points |

`verify --snapshot ID` and `restore-test --snapshot ID` select exactly that snapshot (any non-expired snapshot).

Exit codes:

| Code | Meaning |
| --- | --- |
| 0 | success (`COMPLETED` or `COMPLETED_WITH_WARNINGS`), or for `preflight` no failing check |
| 1 | the job ended `FAILED`, `CANCELLED` or `QUARANTINED`; `preflight` had a failing check; `config validate` found the file invalid; `healthcheck` unhealthy; `create-user` user exists |
| 2 | unknown or disabled `--source`; no snapshot selected; invalid flag combination; `jobs show` unknown id; invalid role/password |
| 3 | `--timeout` expired while waiting (the job keeps running) |
| 4 | the source already has an active job |

When several sources are processed the highest code wins.

Examples:

```bash
docker compose exec worker backup-center run --source production-01
docker compose exec worker backup-center run --source production-01 --no-wait
docker compose exec worker backup-center jobs list --limit 10 --source production-01
docker compose exec worker backup-center jobs show <job-id>
docker compose exec worker backup-center verify --latest
docker compose exec worker backup-center restore-test --latest --source production-01
docker compose exec worker backup-center repository check --source production-01 --level sampled
docker compose exec worker backup-center retention --dry-run
```

Use `exec -T` when scripting (no TTY).

### API

The API is under `/api/v1` and authenticated by the `bc_session` cookie plus the `X-CSRF-Token` header on every non-GET request. There are no API tokens. The OpenAPI schema is in `docs/openapi.json`. The API also serves it at `/api/docs` and `/api/openapi.json`, but the bundled nginx answers 404 for those two paths; reach them from inside the network, for example `docker compose exec api python -c "import urllib.request; print(urllib.request.urlopen('http://127.0.0.1:8000/api/openapi.json').read().decode())"`.

```bash
B=http://localhost:8080/api/v1
curl -s -c jar -H 'Content-Type: application/json' -d '{"username":"admin","password":"..."}' $B/auth/login > login.json
CSRF=$(python3 -c 'import json;print(json.load(open("login.json"))["csrf_token"])')
curl -s -b jar -H "X-CSRF-Token: $CSRF" -X POST $B/sources/production-01/run          # 202 + job JSON, 409 if active
curl -s -b jar $B/jobs?source_id=production-01\&page_size=5
curl -s -b jar $B/jobs/<job-id>/logs
curl -N -b jar $B/jobs/<job-id>/events                                                 # SSE
```

Roles required per endpoint are listed in [SECURITY.md](SECURITY.md#4-rbac-matrix). Failed logins are rate limited (429).

## Read-only Backup Export sources (`application.type: export_import`)

A source whose `ssh.mode` is `read_only_export` never runs a command on the production server; it imports completed exports that the server published itself ([READ_ONLY_EXPORT.md](READ_ONLY_EXPORT.md)). The two settings must go together: `ssh.mode: read_only_export` is valid only with `application.type: export_import`, and an `export_import` source must use that mode. Sources are normally created by the wizard (Read-only Export), not by hand.

| Field | Meaning |
|---|---|
| `ssh.mode` | `ssh` (default, standard) or `read_only_export` (SFTP only; no hooks, no remote commands, no fallback) |
| `ssh.username` | The dedicated export account (default `backup-export`) |
| `application.export_source_id` | The id the production administrator gave the source in `/etc/backup-export/config.yaml`; omitted for the server's own connection source |
| `application.export_provider` | `postgresql_logical`, `gitlab` or `files` |
| `application.server_id` | The `server_id` the exports must carry; a manifest with another one is rejected |
| `application.expected_interval_hours` | How often an export is expected when the server publishes no schedule (overdue after 1.5x + 1 h) |
| `application.discovery_interval_minutes` | How often the scheduler looks for newly published exports (default 30; a read-only listing) |
| `application.import_policy` | `all_missing` (default: every missed export becomes a snapshot, oldest first) or `latest_only` |
| `application.max_manifest_bytes`, `max_artifact_bytes`, `max_exports_listed` | Bounds applied to untrusted remote input |

The schedule of such a source is disabled; the scheduler's discovery interval triggers imports. Retention and offsite replication are the ordinary ones, applied to the imported snapshots.

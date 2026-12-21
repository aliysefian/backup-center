# Reference: toolkit configuration schema

`/etc/backup-export/config.yaml` on the **PRODUCTION SERVER** (root, mode 0600). Parsed strictly: an unknown key is an error that names it. Validate with `sudo backup-export validate-config`.
A fully commented example ships as `config.example.yaml`. Only a production administrator edits this file; Backup Center can propose one but never writes it.

## Top level

| Key | Default | Meaning |
|---|---|---|
| `version` | required | Must be `1` |
| `server_id` | required | The id of this production server. Must equal the production server id registered in Backup Center; a manifest carrying another id is refused. `[a-z0-9][a-z0-9_-]{0,62}` |
| `export` | see below | Directories |
| `postgresql` | none | `instances:` list of PostgreSQL sources |
| `gitlab` | none | `instances:` list of GitLab sources |
| `files` | none | `sources:` list of approved files and directories |
| `retention` | see below | Local retention of published exports |
| `limits` | see below | Resource limits of a run |
| `encryption` | disabled | Optional `age` encryption before publication |

## `export`

| Key | Default | Meaning |
|---|---|---|
| `directory` | `/var/lib/backup-export/sftp-root/exports` | What the SFTP account sees |
| `staging_directory` | `/var/lib/backup-export/private-staging` | Where exports are built; never reachable through SFTP. Must not be inside `directory` |
| `state_directory` | `/var/lib/backup-export/state` | Locks and last-run state |
| `credentials_directory` | `/etc/backup-export/credentials` | One file per `credential_ref` (root, 0600) |

The three directories must live under **one dedicated parent** (default `/var/lib/backup-export`): the publication is a single atomic `rename`, and the generated unit makes exactly that parent writable.

## PostgreSQL source (`postgresql.instances[]`)

| Key | Default | Meaning |
|---|---|---|
| `id` | required | Source id: names the export folder, the units and the import source |
| `enabled` | `true` | `false`: no timer, `run` refuses it (not a failure) |
| `deployment` | required | `docker` (then `container`) or `docker-compose` (then `project` and `service`) |
| `container` | | Container name (`deployment: docker`) |
| `project`, `service` | | Compose project and service, found through Docker's own labels (the Compose file is never parsed) |
| `working_directory` | | Optional absolute path (informational) |
| `databases` | required, non-empty | Explicit database names; nothing is ever added automatically |
| `username` | `postgres` | The backup role |
| `host`, `port` | none, `5432` | TCP instead of the container's local socket (needed to exercise password authentication) |
| `credential_ref` | none | File name in `credentials_directory` holding the password; omit for trust/peer authentication |
| `globals_backup` | `false` | Also `pg_dumpall --globals-only` (roles, tablespaces) |
| `globals_role_passwords` | `false` | Include role password hashes (needs a superuser; the artifact becomes sensitive) |
| `compression` | `6` | pg_dump compression 0-9 |
| `schedule` | see [schedule](#schedule) | |
| `retention` | the global one | Per-source override of `retention` |

## GitLab source (`gitlab.instances[]`)

| Key | Default | Meaning |
|---|---|---|
| `id`, `enabled`, `deployment`, `container`, `project`, `service`, `working_directory` | as above | |
| `config_files` | `[/etc/gitlab/gitlab.rb]` when empty | Paths **inside the container** (files or directories) archived as `gitlab-config.tar` |
| `include_secrets` | `false` | Adds `/etc/gitlab/gitlab-secrets.json`; marks the archive sensitive |
| `skip` | none | Components passed as `SKIP=` to `gitlab-backup create` |
| `backup_path` | `/var/opt/gitlab/backups` | `gitlab_rails['backup_path']` inside the container |
| `schedule`, `retention` | | |

## Files source (`files.sources[]`)

| Key | Default | Meaning |
|---|---|---|
| `id`, `enabled` | `true` | |
| `path` | required | Absolute path of the application's own file or directory. System secrets, SSH keys, Docker credentials, `/root`, `/proc`, `/sys`, `/dev`, the Docker socket and paths that are too broad (`/`, `/var`) are refused |
| `sensitive` | `false` | Mark the artifact as containing secrets |
| `excludes` | none | Relative patterns without `..` |
| `schedule`, `retention` | | |

## `schedule`

| Key | Default | Meaning |
|---|---|---|
| `on_calendar` | `*-*-* 02:30:00` | A systemd `OnCalendar` expression |
| `jitter_seconds` | `300` | `RandomizedDelaySec` of the timer |
| `expected_interval_hours` | `24` | How often an export is expected; Backup Center calls a source overdue after 1.5x this plus an hour |

## `retention`

| Key | Default | Meaning |
|---|---|---|
| `minimum_age_hours` | `72` | An export younger than this is never deleted |
| `keep_last_successful` | `3` | The newest N exports of each source are never deleted |
| `max_export_bytes` | none | If protected exports alone exceed this, generation is deferred (`storage_pressure`); nothing protected is deleted |

An export is deleted only if it is **both** older than `minimum_age_hours` **and** not among the newest `keep_last_successful`.

## `limits`

| Key | Default | Meaning |
|---|---|---|
| `max_concurrent_backups` | `1` | Backup slots on this server |
| `min_free_disk_percent` | `20` | A run is refused below this free space |
| `max_staging_bytes` | 107374182400 | Private staging may not exceed this |
| `max_execution_minutes` | `180` | Deadline of one run; the unit's `TimeoutStartSec` is this plus five minutes |

## `encryption`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `false` | Encrypt every artifact with `age` before publication; fails closed if `age` is missing |
| `age_recipients` | none | Public keys (`age1…`) only. Keep the private key off Backup Center |

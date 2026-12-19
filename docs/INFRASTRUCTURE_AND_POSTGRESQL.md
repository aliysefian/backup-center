# Docker infrastructure, PostgreSQL logical backup and Backup Groups

> New here? Follow the [step-by-step tutorial](TUTORIAL_INFRASTRUCTURE_POSTGRESQL.md) first; this page is the reference.

This page covers four connected features. All of them build on the existing platform (SSH pull, restic, the durable stage engine
of [application-aware backups](APPLICATION_AWARE_BACKUP.md)); nothing in the classic sources changes.

* **Infrastructure discovery**: a read-only inventory of Docker, Compose projects, standalone containers, volumes and PostgreSQL instances on a server.
* **PostgreSQL logical backup** (`postgresql_logical`): one `pg_dump --format=custom` per database, plus optional roles, resumable per database.
* **Backup Groups**: the recoverable components of one application tracked together.
* **Compose configuration backup** (`compose_config`) and **resource-aware scheduling**.

**Not provided:** point-in-time recovery, WAL archiving, physical backups, `pg_basebackup`, pgBackRest/Barman, replication management,
automated production recovery, MySQL/MariaDB/MongoDB. A logical backup restores the state **at the time each dump started**; changes made afterwards are lost.

```mermaid
flowchart LR
  S[Registered server] -->|read-only docker commands over SSH| D[Discovery]
  D --> I[(Inventory: projects, services, containers, volumes, PostgreSQL)]
  I --> C[Coverage evaluation]
  I --> W[PostgreSQL wizard]
  W --> P[postgresql_logical source]
  P --> B[Backup: per-database dumps]
  B --> R[(restic repositories)]
  C -->|protected / not protected| UI[Infrastructure page]
  G[Backup Group] --> P
  G --> F[compose_config source]
```

## 1. Discovery

Register a server on **Infrastructure**. A server *references* an existing connection source (SSH key, host key and credentials stay where
they are and are never copied). **Discover** runs read-only `docker` commands (inspect, ps, volume ls, compose labels); it never starts,
stops, restarts or reconfigures anything, and it may run while a backup of the same source is running.

What is recorded, with a **stable key** per resource so a recreated container is the same resource and produces no duplicates:

| Resource | Key |
|---|---|
| Compose project | `cp/<project>` |
| Service | `svc/<project>/<service>` |
| Container | `ct/<project>/<service>/<n>` or `ct/standalone/<name>` |
| Volume | `vol/<name>` |
| PostgreSQL instance | `pg/<container key>` |
| Database | `<instance key>/db/<name>` |

* PostgreSQL is recognised by image and listening port signals, never by name alone; the result is *candidate* until confirmed by the wizard probe.
* **Environment values are never stored.** Only variable names and a small allow-list of hints (`POSTGRES_USER`, `POSTGRES_DB`, `PGPORT`, `*_FILE` references) are kept. Passwords are never imported automatically.
* **Lifecycle:** a resource that disappears is marked `missing` and kept; it is never deleted. A stopped container is not a configuration change. Each run records a diff (added, changed, missing).
* Optional scheduled discovery: set `discovery.scheduled` and `interval_hours` on the server (default 24 h when enabled). One discovery at a time is queued per server.
* Notifications: `infra_new_postgres`, `infra_new_unprotected_database`, `infra_compose_changed`, `infra_postgres_unavailable`, `infra_discovery_failed`.

## 2. Coverage intelligence

Coverage is computed on demand from the configuration of your sources, never guessed:

| Status | Meaning |
|---|---|
| Protected | An enabled source includes this resource and has a usable backup |
| Partially protected | Some databases/components covered, others not |
| Not protected | Nothing backs it up |
| Excluded | You marked it intentionally excluded (not counted as a failure) |
| Unsupported / Unknown / No persistent data | Cannot be evaluated, or nothing to protect |

Methods: PostgreSQL logical, PostgreSQL classic source, GitLab native, Docker volume, file backup, Compose configuration. Coverage says "a backup *is configured*";
the backup's own verification level is shown separately. Creating a second source for something already covered requires `allow_duplicate`.

## 3. PostgreSQL logical backup

### Create it
**Sources → New → PostgreSQL logical** (or **Back up** on an instance in Infrastructure). The ten-step wizard: Server, PostgreSQL instance, Credentials & discovery, Database scope, Global objects, Storage destination,
Schedule & retention, Verification policy, Preflight checks, Review & save. A new source starts **disabled**; scheduling is confirmed explicitly.

### Fields
| Field | Meaning |
|---|---|
| `infra_resource_key` | Link to the discovered instance |
| `deployment`, `container` / `compose_*` | How the instance is reached (`docker`, `docker-compose`) |
| `maintenance_database` | Database used for catalog queries (default `postgres`) |
| `host`, `port`, `username` | Connection from inside the container (empty host = local socket) |
| `auth` | `none` (trust/peer), `password_file` (secret stored by Backup Center, write-only), `container_file` (Docker secret path **inside** the container) |
| `databases` | Databases you approved (exact names) |
| `exclude_databases` | Never backed up |
| `auto_include_new` | Default **off**: a new database is reported as unprotected, not silently included |
| `globals_enabled` | Also dump roles/tablespaces with `pg_dumpall --globals-only` |
| `globals_role_passwords` | Default **off**: role password hashes need a superuser and make the artifact sensitive |
| `compression` | 0-9 for the custom format |
| `verify_archives` | Check each dump with `pg_restore --list` |
| `expected_extensions` | Extensions that must appear in each dump |
| `nice`, `instance_slots`, `lock_wait_timeout_seconds` | Resource and lock behaviour |

### Accounts and privileges
Use a dedicated role. It needs `CONNECT` on each database and read access to everything it dumps (on PostgreSQL 14+ membership in `pg_read_all_data` is the simplest).
**It does not need, and Backup Center never creates, a superuser.** Without superuser, globals are dumped with `--no-role-passwords`.
Row-level security, ownership or ACLs can make a dump incomplete; Backup Center checks per-database permissions up front and reports a **partial** result naming the database rather than failing silently.

### Authentication and secrets
The password is sent over the SSH session's standard input into the environment of the remote process: it never appears in argv, process listings, logs, API responses, manifests or the UI.
Database names are always passed as one quoted connection string (never as a bare `-d` argument) and are never interpolated into SQL; control characters are rejected.

### Supported versions
`pg_dump` runs **inside the target container**, so the client always matches the server. Any PostgreSQL version whose image ships `pg_dump` and `pg_restore` works; test your major version with restore verification (§7).

### How a run works and how it resumes
```mermaid
sequenceDiagram
  participant W as Worker
  participant H as Host (detached jobs)
  participant R as Repositories
  W->>H: preflight, lock, scope (list databases, check permissions)
  loop each approved database
    W->>H: start pg_dump (nohup, flock) to .partial
    H-->>H: atomic rename on exit 0
  end
  W->>H: instance.json (versions, extensions, scope)
  W->>H: rsync pull (resumable)
  W->>W: SHA-256, pg_restore --list
  W->>R: restic commit, then remote cleanup
```
Stages are checkpointed in the database (preflight, lock, generate, artifacts, config, transfer, verify, commit, cleanup). After an SSH loss or worker restart:
* a dump already **finished** on the host is reused; one still **running** is waited for; each `pg_dump` is started **exactly once**;
* an interrupted transfer resumes; a transient failure is retried with backoff;
* remote artifacts are removed **only after** they are durably stored.

If some databases fail and others succeed, the snapshot is marked **partial** and names what is missing; a required-database failure does not produce a green backup.
The execution timeline shows each database (dump state, size, transfer, `pg_dump` runs, error).

### Consistency
`DATABASE_LOGICAL`: each database is consistent as of its own dump, **not consistent across databases**, with no point-in-time recovery. Writers are not stopped.

## 4. Verification levels

| Level | Check | Result class |
|---|---|---|
| 1 | SHA-256 of every artifact after transfer | CHECKSUM_VERIFIED |
| 2 | `pg_restore --list`: database identity, versions, extensions | STRUCTURE_VERIFIED |
| 3 | Recovery readiness: compatible tools/versions, globals, secrets and extensions available | reported on the snapshot |
| 4 | Isolated restore into a throw-away instance through the `restore-db` service (`--exit-on-error`) | RESTORE_VERIFIED |

Only `RESTORE_VERIFIED` is shown as green. Level 4 restores **only the databases**, not globals, and says so in its report. Restores are never run into production automatically.
Trigger it from a snapshot (`POST /snapshots/{id}/application-restore-test`); notifications: `pg_auth_failed`, `pg_insufficient_permissions`, `pg_backup_partial`.

## 5. Backup Groups

A group references existing sources as **components** (database, files, Compose configuration, application) with roles, required/optional flags and dependencies ("runs after").
```mermaid
flowchart TD
  G[Group run] --> A[Compose configuration]
  G --> B[PostgreSQL logical]
  B --> C[Media files]
  A -.reused if recent.-> S[(snapshots)]
```
* The group has **no retention of its own**; each source keeps its retention, so groups cannot conflict with them.
* A component whose source already has an active job **adopts** it instead of starting a second one.
* **Retry failed components** re-runs only what failed and **reuses** valid snapshots; `reuse_recent_minutes` skips components backed up recently.
* A group can have a daily schedule. Deleting a source that belongs to a group is blocked.
* A group is **Protected** only when every required component has a fresh, complete backup. Chips also show *Stale* and *Verification required* (database components not proven restorable).
* A group coordinates components; it does **not** make them transactionally consistent with each other.
* From Infrastructure, **Create group** on a Compose project suggests components from real coverage.

## 6. Compose configuration backup

`compose_config` archives an explicit, reviewed list of files and records sanitised deployment metadata. Nothing is executed (no `docker compose config`, no `up`) and the project directory is never copied wholesale.

| Field | Meaning |
|---|---|
| `project` | Compose project name (linked to `cp/<project>` via `infra_resource_key`) |
| `config_files` | Compose files and overrides (absolute paths) |
| `env_files` | Environment files you explicitly approve. They may hold secrets: the artifact is marked sensitive and downloading it needs an acknowledgement |
| `extra_files` | Other approved configuration files |
| `include_metadata` | Images, tags, digests, mounts, networks and environment variable **names**; never values |

Directories are rejected. Secrets referenced by the configuration (environment values, Docker secrets) are not part of this backup unless you listed the files. A change in the project definition raises `infra_compose_changed`.

## 7. Resource-aware scheduling

Per server (Infrastructure → server → Policy):

| Setting | Effect |
|---|---|
| Max concurrent backups / database backups | Enforced when a worker claims a job, inside the global `max_parallel_jobs` |
| Transfer bandwidth limit | rsync `--bwlimit`; transfer slots limit concurrent transfers (best-effort) |
| Backup window | Scheduled jobs outside the window are deferred; manual runs are not |
| Load threshold + defer on high load | Checked in preflight; manual and resumed executions are exempt |
| Min free disk | Preflight blocks a backup that cannot fit |
| Jitter | Random delay spreading simultaneous scheduled starts |
| Priority (-10..10) | Higher runs first among waiting jobs |
| Max deferral | After this a deferred job runs anyway; it is never starved |

Deferral re-queues the job **without consuming a retry**; the reason and time are shown on the job.

## 8. Manual PostgreSQL recovery
1. Extract the snapshot (Recovery → download, or `restic restore`). Sensitive artifacts need an explicit acknowledgement.
2. Create or choose an **empty target** (never production first): restore roles with `psql -f globals.sql` if you backed them up.
3. `pg_restore --exit-on-error --create -d postgres database.dump` (or `-d newdb`). Use `--jobs` for large dumps.
4. Compare row counts with `recovery_inventory` from the manifest.
Backup Center never restores into production by itself.

## 9. Troubleshooting
| Symptom | Cause / action |
|---|---|
| Database shown as unprotected | Not approved in the source, or `auto_include_new` is off. Add it or mark it excluded |
| `pg_auth_failed` | Wrong or rotated password; edit the source and re-enter it |
| `pg_insufficient_permissions` / partial | Role cannot read some objects; grant `pg_read_all_data` or fix RLS/ACLs |
| Backup deferred | Window, load or per-server limit; see the reason on the job; it runs after `max_deferral_minutes` at the latest |
| Resource shown missing | The container/volume is gone from Docker; it is kept for history |
| Level 4 fails | Read the restore report: extension missing, version mismatch, or object error (`--exit-on-error`) |

## 10. Upgrade and rollback
1. Take a metadata backup and note the running image.
2. Deploy the new image: migration `0009` runs on start. It is additive (inventory, groups and job columns), changes no existing row, and recreates the unique active-job index.
3. Register a server and run discovery; create sources disabled; run one manual backup; verify with Level 4 on a non-production host; then enable schedules.
4. **Rollback:** stop the stack, restore the pre-upgrade metadata database, start the previous image (`downgrade()` refuses). Disable or delete `postgresql_logical` and `compose_config` sources first; older images reject them. Backup data in repositories is unaffected.
See [UPGRADE_NOTES](UPGRADE_NOTES.md) (0009). Design background: [infrastructure-discovery-audit](infrastructure-discovery-audit.md).

## 11. API summary
`/infrastructure/servers` (CRUD, `/discover`, `/runs`, `/tree`, `/coverage`), `/infrastructure/summary`, `/infrastructure/resources/{id}/postgres`, `PATCH /infrastructure/resources/{id}` (exclude),
`/groups` (CRUD, `/run`, `/runs`, `/runs/{id}/retry`). Viewer can read, operator can run, admin can change. Full schema: [openapi.json](openapi.json).

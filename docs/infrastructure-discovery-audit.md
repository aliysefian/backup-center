# Docker infrastructure discovery, PostgreSQL logical backup and Backup Groups: audit and plan

Status: audit (Phase 0) on branch `feature/docker-infrastructure-logical-backup`, based on `main` after the application-aware backup work (migration 0008). Everything below was verified in the source code, not taken from documentation.

## 1. What exists

| Requirement | Finding |
| --- | --- |
| **Provider registry** | `providers/application/registry.py` + `base.py` (contract: discover, validate, preflight, prepare, create_backup, discover_artifacts, capture_configuration, verify, describe, cleanup, optional `validate_reuse` / `recovery_inventory`). Only `gitlab` is registered. `SourceConfig.application` is typed `GitLabConfig | None` (no discriminator yet). |
| **PostgreSQL backup (classic)** | `providers/postgresql/remote.py::RemotePostgres` and `backup/pipeline.py::stage_database_backup`. Modes `host`, `docker` (`docker exec -i -e PGPASSWORD <container> pg_dump …`) and `tunnel`. `pg_dump --format=custom`, one artifact per database, optional `pg_dumpall --globals-only --no-role-passwords`, password delivered on SSH **stdin** (never argv, never disk), `nice`/`ionice`. Sequential, version check (`pg_dump` older than server is refused). Dumps run in a **foreground SSH session** and are executed again from scratch whenever a job is retried (`make_remote_dir` does `rm -rf`). It lives in the classic pipeline, not in the application registry. |
| **PostgreSQL verification** | `recovery/restore_test.py`: restore into the isolated `restore-db` Compose service (no route out, tmpfs, throwaway database, always dropped), `pg_restore --exit-on-error --no-owner --no-privileges`, timeouts, application checks (required schemas/tables/extensions, row counts, queries, media references), recorded in `job_resources`. `pg_restore --list` structure check in `providers/postgresql/local.py::list_archive`. |
| **Docker discovery** | `providers/application/gitlab/discovery.py` (`docker ps -a`, `docker inspect`, in-container reads) is GitLab-specific and per-container; there is no server/compose-project/volume inventory, no persisted discovery results, no history. |
| **Server entity** | **None.** The SSH endpoint is part of each source (`SourceConfig.ssh`); several sources can point at the same host. |
| **Grouping of sources** | **None.** |
| **Remote execution, SSH, host keys** | `providers/ssh/client.py` (argv quoting, strict host-key checking), `providers/ssh/ops.py`, `providers/application/gitlab/remote.py` (detached generation under `nohup setsid` + `flock`, `pid`/`exit` files, `probe`, `container_runs`). The detached protocol is generic but its file names are fixed (`pid`, `exit`, `gitlab-backup.log`). |
| **Durable stages / retry / resume** | `providers/application/stages.py` (`ExecutionStore`, `StageRunner`) and `runner.py`, persisted in `application_executions` (one row per job). Stage records and `remote`/`info` JSON are free-form, so per-database state fits without schema changes. The runner is provider-generic but has GitLab-specific constants (stage list, `gitlab` sub-directory, messages, `_tidy_remote`). |
| **Locking** | One active job per source (partial unique index on `jobs`, built from the state list; exempt kinds: `connection_test` only), remote `flock`, `ActiveJobExists`. **No** per-server or per-instance concurrency limit: `claim_next` counts running jobs globally (`max_parallel_jobs`, default 1). |
| **Scheduling** | `scheduler/service.py`: per-source schedule (`schedule.times`, timezone, misfire policy), leader lease, `schedule_key` de-duplication. No jitter, windows, priorities, deferral or server policy. `rsync` directories have `bandwidth_limit_kbps`; nothing server-wide. |
| **Storage, retention, offsite** | restic per source, signed manifest, `services/retention.py` (GFS, keeps last known-good and pinned, protects snapshots with pending replication), `services/offsite.py` replication queue independent of local commit. All reusable unchanged. |
| **Manifest** | `verification/manifest.py::build_manifest(extra=…)`; `stage_commit` accepts `Run.manifest_extra`, classes, guarantees. Consistency classes exist as strings (no `DATABASE_LOGICAL` value yet). |
| **Credentials** | Files with mode 0600 under `data/secrets/<source>/` (`ssh_key`, `known_hosts`, `pg_password`), write-only API, secret presence flags. Not encrypted at rest by the application (same finding as the GitLab audit). |
| **AuthZ / audit** | viewer < operator < admin, `auth.audit`. No per-server permissions: roles are global. |
| **Notifications** | `monitoring/notify.py` fixed `EVENTS`, per-event policy, de-duplication by key. |
| **Frontend** | React/Vite, wizard pattern (`GitLabWizard`), `ExecutionTimeline`, `Applications` page; no Infrastructure page. |

## 2. Gaps and conflicts with the requirements

1. **No suitable PostgreSQL provider in the application registry.** The classic PostgreSQL code cannot be resumed per database (retry re-runs everything from a clean remote directory) and keeps dumps inside a foreground SSH session, which is the root cause already documented for Docker volumes. It also cannot take part in groups with checkpointed stages. Conflict with "extend the existing provider, do not create a second one". **Decision:** the new `postgresql_logical` provider is an *application-registry provider that reuses the existing `RemotePostgres` command construction, `PostgresConfig`, `DatabaseConfig`, `list_archive` and `restore_test` code*; classic `postgresql` sources keep working untouched and are never migrated automatically. This avoids duplicating pg_dump logic while giving resumable, per-database execution.
2. **No server entity, no inventory, no history.** A server is `(host, port, ssh user)` plus credentials that live in a source. **Decision:** `infra_servers` rows point at a *connection source* (an existing source whose SSH credentials are used). Credentials are therefore never duplicated, and host-key pinning is inherited.
3. **Discovery would be blocked by an active backup** on the same source (the active-job index only exempts `connection_test`). **Decision:** migration 0009 recreates the partial unique index so that `app_discovery` and `infra_discovery` are exempt as well (read-only jobs).
4. **No per-server concurrency, priorities, deferral.** **Decision:** add `jobs.server_key` (additive, nullable) set at enqueue, a per-server policy (JSON on `infra_servers`) enforced in `claim_next`, and a non-retry-consuming *deferral* for load/disk/window conditions with a maximum deferral time.
5. **Detached protocol has fixed file names.** **Decision:** generalise `launch_generation`/`probe` with an optional tag (default keeps the GitLab names), so each database dump has its own `pid`/`exit`/log and is reconciled independently.
6. **Runner is partly GitLab-specific.** **Decision:** parametrise the provider-specific parts (stage list per provider, artifact sub-directory, cleanup hook) instead of copying the runner.
7. **Per-server permissions** do not exist. **Decision:** keep the global roles (documented), do not invent a second permission system.
8. **Isolated restore.** The existing `restore-db` service is the isolated PostgreSQL environment for Level 4 and is reused; no new container orchestration on production hosts is needed.

## 3. Design

* **Inventory** (`infra_servers`, `infra_resources`, `infra_discovery_runs`): resources have a *stable key* (`server/compose-project/service` for compose services; `server/container-name` for standalone; `server/volume`; `<instance key>/db/<name>`), a kind, a parent, JSON attributes, status `present|missing`, `first_seen_at`, `last_seen_at`, `changed_at`. Container recreation does not change the key; scaled services get `…/service#<replica>`; nothing is ever deleted when it disappears (status `missing`). Discovery runs store a diff (added, removed, changed images, changed mounts, changed databases).
* **Discovery** is a read-only worker job over the existing SSH client: `docker version`, `docker info`, `docker ps -a --format '{{json .}}'`, `docker inspect`, `docker volume ls`, `docker compose ls --all`. Environment values of containers are **never** stored; only names of variables and approved references. PostgreSQL detection combines image, labels, exposed port and an in-container `command -v pg_dump` probe; an instance is `confirmed` only after a successful catalog query, otherwise `suspected`.
* **PostgreSQL logical provider** (`postgresql_logical`): config `instance` (server, container or compose service, port, user, credential reference), `databases` policy (`mode: all|selected`, `include`, `exclude`, `auto_include_new` default false), `globals` (`enabled`, `role_passwords` default false), `staging`, `lock_timeout`, `nice`. Per database a detached `pg_dump --format=custom` into a partial name, atomically renamed after exit 0, `pg_restore --list` readable, SHA-256; state per database in `ApplicationExecution.info.databases`. Sequential per instance by default.
* **Backup Groups** (`backup_groups`, `backup_group_components`, `backup_group_runs`): components reference existing sources; a run enqueues component jobs in dependency order (adopting an already active job of the same source instead of starting a second one), and a status function derives `SUCCESSFUL / PARTIALLY_SUCCESSFUL / FAILED / RUNNING / STALE / VERIFICATION_REQUIRED` and protection `PROTECTED / PARTIALLY_PROTECTED / NOT_PROTECTED`.
* **Compose configuration** is an application provider (`compose_config`) with an explicit file scope and sanitised deployment metadata (images, digests, mounts, networks, variable *names*).
* **Coverage** is computed on demand from the real configuration of existing sources, never stored as truth.

## 4. Milestones

1. Audit and foundation (this document, migration, inventory models).
2. Docker discovery (parsing, stable identities, lifecycle, API).
3. PostgreSQL logical provider (detection, database discovery, dumps, globals, manifest).
4. Reliability and storage (per-database resume, concurrency, retention protection, verification).
5. Backup Groups and compose configuration.
6. UI, resource-aware scheduling, notifications.
7. Isolated restore verification, tests, documentation, upgrade.

## 5. Out of scope (as specified)

PITR, WAL archiving/shipping, pgBackRest, Barman, physical backups, `pg_basebackup`, replication management, automatic production recovery, automatic PostgreSQL configuration changes, other database engines.

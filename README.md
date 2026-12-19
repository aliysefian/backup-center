# Backup Center

A self-hosted, pull-based backup and disaster-recovery platform. One backup server connects to your production servers over SSH, pulls PostgreSQL dumps and directory trees, verifies them at several levels (checksums, archive structure, an actual restore into an isolated PostgreSQL, application-level checks), and publishes them as signed, immutable snapshots on local storage. A web UI, a CLI and a REST API drive it.

Production servers hold no credentials for the backup server and run no agent. Everything is Docker Compose on a single host.

## Features

Implemented in this repository:

* **Sources over SSH**: key authentication with mandatory host-key pinning (`StrictHostKeyChecking=yes`, cannot be disabled), UI host-key discovery that requires out-of-band confirmation.
* **PostgreSQL**: `pg_dump` custom format per database plus optional `pg_dumpall --globals-only` (role passwords excluded by default); modes `host`, `docker` (`docker exec`) and `tunnel` (SSH port forward); password sent over SSH stdin, never in argv.
* **Docker**: named volumes (read-only `tar` in a throwaway helper container), bind-mounted directories, `docker inspect` configuration and compose files, with optional pause/stop of containers during the copy (always resumed); see [docs/BACKUP_CONFIGURATION.md](docs/BACKUP_CONFIGURATION.md#docker).
* **Application-aware backups (GitLab)**: GitLab's own `gitlab-backup create` for Docker and Docker Compose installations, run detached on the host so a lost SSH connection or a worker restart resumes instead of regenerating; configuration and secrets captured separately; separate consistency and verification classes; stage timeline in the UI; optional isolated restore verification; see [docs/APPLICATION_AWARE_BACKUP.md](docs/APPLICATION_AWARE_BACKUP.md).
* **Docker infrastructure discovery, PostgreSQL logical backup and Backup Groups**: read-only discovery of Compose projects and PostgreSQL instances with coverage intelligence, per-database `pg_dump` that resumes per database, Compose configuration backup, groups of recoverable components, per-server scheduling limits, and verification up to an isolated restore; see [docs/INFRASTRUCTURE_AND_POSTGRESQL.md](docs/INFRASTRUCTURE_AND_POSTGRESQL.md).
* **Read-only Backup Export**: the safest connection mode. The production server makes its own PostgreSQL, GitLab and file backups with a small local toolkit and publishes only finished ones; Backup Center downloads them over chrooted, read-only SFTP with no command channel, so a compromised Backup Center cannot run commands, reach Docker or change anything on the server. Resumable imports, a pinned host key, local retention on the server, a guided migration from standard SSH; see [docs/READ_ONLY_EXPORT.md](docs/READ_ONLY_EXPORT.md) and the [threat model](docs/security/read-only-export-threat-model.md).
* **Directories** via rsync: incremental persistent mirror, excludes, bandwidth limit, symlink policies (`skip`, `preserve_safe`), unstable-file detection with retries.
* **Verification levels**: transfer inventory, end-to-end SHA-256 (source versus copy), archive structure (pg_restore list, tar/gzip/bz2/xz/zip), restore test in an isolated PostgreSQL (`restore-db`, tmpfs, no network route out), application checks (required schemas/tables/extensions, row counts, SQL queries, database-to-media references), repository checks (metadata/sampled/full) and snapshot re-verification. Results are a per-resource matrix; "not tested" is never shown as passed.
* **Signed manifests**: per-snapshot `manifest.json`, HMAC-SHA256 `manifest.sig`, `checksums.sha256`, backup report with the consistency guarantee text.
* **Storage**: encrypted, deduplicated restic repositories per source (default) or plain filesystem snapshots; atomic publication by rename on one filesystem; quarantine of anything that fails integrity; fail-safe storage markers against unmounted disks.
* **Scheduling**: per-source daily schedule with one or more times per day and a timezone, persistent next-run, misfire policy (`run_once`/`skip`, at most one catch-up), leader-locked scheduler, duplicate-run protection.
* **Reliable execution**: durable SQLite job queue, leases and heartbeats, automatic retry with backoff, resume after worker crash or restart, at most one active job per source (enforced by a database index), live logs over SSE with replay.
* **Retention**: GFS (daily/weekly/monthly/yearly) per source, last known-good and pinned snapshots always kept, dry run and apply, restic forget + prune.
* **Recovery**: browse and compare snapshots, export with verification, restore test, documented manual and no-application recovery procedures, and `backup-center admin rebuild-index` to rebuild the snapshot index from signed manifests after losing `metadata.db`.
* **Security**: Argon2id, cookie sessions (`HttpOnly`, `SameSite=Strict`), CSRF header, login rate limiting, viewer/operator/admin roles, audit log, write-only secret upload, non-root read-only containers with all capabilities dropped, segmented networks, hardened nginx.
* **Monitoring**: health and readiness endpoints, Prometheus metrics (internal network), notifications (email, Telegram, webhook) with de-duplication.
* **Demo stack**: a simulated production server with PostgreSQL, media files and fault injection.

## Quick start (production)

```bash
cp .env.example .env && $EDITOR .env            # set BACKUP_ROOT (dedicated disk recommended)
./infrastructure/scripts/init-storage.sh         # directories, markers, secrets   (make init)
# back up secrets/restic_password and secrets/manifest_signing_key somewhere safe NOW
cp config/backup.example.yaml config/backup.yaml && $EDITOR config/backup.yaml   # optional; or use the UI
docker compose up -d --build                     # (make up)
cat "$BACKUP_ROOT/data/initial_admin_password"   # log in at http://127.0.0.1:8080, change the password
docker compose exec worker backup-center run --source production-01
```

Step by step: [docs/INSTALLATION.md](docs/INSTALLATION.md). Hardening, TLS: [docs/PRODUCTION_SETUP.md](docs/PRODUCTION_SETUP.md).

## Quick start (demo)

```bash
./infrastructure/scripts/init-storage.sh
./infrastructure/demo/setup-demo.sh              # test-only keys and passwords
docker compose -f docker-compose.yml -f docker-compose.demo.yml up -d --build      # (make demo)
```

The demo adds a simulated production server (`demo-prod`) with the `bookdb` and `bookdb_new` databases, media files and an existing-backups directory. Never use its credentials anywhere else. Details: [docs/INSTALLATION.md](docs/INSTALLATION.md#9-the-demo-stack).

Make targets: `init up down logs ps demo demo-down demo-reset venv test lint typecheck integration frontend-test frontend-build openapi lock` (`make help` lists them). `make test` runs the backend unit tests; `make integration` runs `tests/integration` against the running demo stack (`DEMO_STACK=1`).

## Repository layout

```
backend/                 Python package backup_center (API, worker, scheduler, CLI), migrations, tests, Dockerfile
frontend/                React + TypeScript SPA (Vite), unit tests, Playwright specs, Dockerfile (builds and serves via nginx)
infrastructure/
  scripts/init-storage.sh   storage layout, markers, secret generation
  nginx/                    nginx.conf, proxy_params.conf, tls.conf.example
  restore-test/             Dockerfile of the isolated restore PostgreSQL
  demo/                     setup-demo.sh and the simulated production server image
config/                  backup.example.yaml, backup.demo.yaml
docker-compose.yml       production stack
docker-compose.demo.yml  demo overlay
.env.example             compose-level variables
tests/integration/       end-to-end tests against the running demo stack
docs/                    documentation (below); docs/openapi.json is the API schema
secrets/                 generated secrets and source credentials (not in BACKUP_ROOT)
```

## Documentation

Planned reliability, recovery, and UI work: [roadmap.md](roadmap.md). How a release is gated: [docs/RELEASING.md](docs/RELEASING.md); upgrade, restore and rollback per migration: [docs/UPGRADE_NOTES.md](docs/UPGRADE_NOTES.md).

The documentation is also available as a searchable React site on GitHub Pages, including an interactive tour of the operator UI. The site source is in `site/`; pushes to `main` that change `docs/` or `site/` are deployed by `.github/workflows/pages.yml`.

The tour uses desktop and mobile screenshots of the real frontend with sample data. To refresh them after a UI change, run `cd frontend && CAPTURE_DOCS=1 npx playwright test e2e/docs-capture.spec.ts --workers=1`, then build the docs with `cd ../site && npm run build`.

Run it locally with `cd site && npm ci && npm run dev`.

| Document | Content |
| --- | --- |
| [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) | components, state machine, queue and leases, storage and atomic publication, data model, design decisions |
| [docs/INSTALLATION.md](docs/INSTALLATION.md) | install from scratch, first admin, demo |
| [docs/PRODUCTION_SETUP.md](docs/PRODUCTION_SETUP.md) | TLS and reverse proxy, hardening, go-live checklist |
| [docs/SSH_SETUP.md](docs/SSH_SETUP.md) | least-privilege SSH account, key restrictions, host-key verification |
| [docs/POSTGRESQL_SETUP.md](docs/POSTGRESQL_SETUP.md) | backup role, pg_dump version rules, modes, `bookdb` / `bookdb_new` |
| [docs/STORAGE_CONFIGURATION.md](docs/STORAGE_CONFIGURATION.md) | layout, dedicated disk, markers, permissions, capacity, quarantine |
| [docs/OFFSITE_STORAGE.md](docs/OFFSITE_STORAGE.md) | optional AWS/ParsPack/generic S3 repositories, encrypted replication, recovery, provider limitations |
| [docs/phase-1-implementation-audit.md](docs/phase-1-implementation-audit.md) | current offsite architecture, data safety assessment and remaining work |
| [docs/phase-1-implementation-report.md](docs/phase-1-implementation-report.md) | verified changes, test results and outstanding disaster recovery acceptance |
| [docs/APPLICATION_AWARE_BACKUP.md](docs/APPLICATION_AWARE_BACKUP.md) | GitLab native backups: how they work, every field, stages, retry and resume, consistency and verification classes, hooks, restore verification, troubleshooting, upgrade |
| [docs/TUTORIAL_INFRASTRUCTURE_POSTGRESQL.md](docs/TUTORIAL_INFRASTRUCTURE_POSTGRESQL.md) | Step-by-step tutorial with diagrams: discover a Compose app, back up PostgreSQL, verify, group, schedule, recover |
| [docs/TUTORIAL_READ_ONLY_EXPORT.md](docs/TUTORIAL_READ_ONLY_EXPORT.md) | Step-by-step tutorial for Read-only Backup Export (the website has an interactive version: *Interactive setup guide*) |
| [docs/READ_ONLY_EXPORT.md](docs/READ_ONLY_EXPORT.md) | Read-only Backup Export: architecture, installation on Ubuntu/Debian, OpenSSH chroot, configuration, providers, import and resume, retention, encryption, key rotation and revocation, migration, troubleshooting |
| [docs/security/read-only-export-threat-model.md](docs/security/read-only-export-threat-model.md) | What a fully compromised Backup Center can and cannot do to a production server, and the residual risks |
| [docs/INFRASTRUCTURE_AND_POSTGRESQL.md](docs/INFRASTRUCTURE_AND_POSTGRESQL.md) | Discovery, coverage, PostgreSQL logical backup (fields, privileges, resume, verification levels, manual recovery), Backup Groups, Compose config, scheduling, upgrade and rollback |
| [docs/application-aware-backup-audit.md](docs/application-aware-backup-audit.md) | code audit and root cause of repeated live-volume backups |
| [docs/BACKUP_CONFIGURATION.md](docs/BACKUP_CONFIGURATION.md) | full YAML reference, consistency modes, scheduling, CLI and API |
| [docs/INTEGRITY_VERIFICATION.md](docs/INTEGRITY_VERIFICATION.md) | what each verification level proves, statuses, final job states |
| [docs/RESTORE_GUIDE.md](docs/RESTORE_GUIDE.md) | Recovery center, restore test limits, manual full-recovery validation |
| [docs/DISASTER_RECOVERY.md](docs/DISASTER_RECOVERY.md) | recovery without the application, secret escrow, metadata database, RPO/RTO |
| [docs/SECURITY.md](docs/SECURITY.md) | threat model, secrets, RBAC, audit, hardening, networks, mounts |
| [docs/TROUBLESHOOTING.md](docs/TROUBLESHOOTING.md) | symptom, cause, fix |
| [docs/OPERATIONS_RUNBOOK.md](docs/OPERATIONS_RUNBOOK.md) | daily/weekly/monthly tasks, rotations, upgrades, retention, monitoring |

## Status and known limitations

State of the project: the backend (API, worker, scheduler, CLI) has 54 passing unit tests (`make test`); CI is defined in `.github/workflows/ci.yml`. `tests/integration/` (`test_demo_stack.py`, `test_demo_features.py`) exercises the real demo stack: verified publication, incremental and deduplicated runs, concurrent-run rejection, corruption and restore-failure quarantine, low disk, missing storage marker, bad host key, unreadable directory, SSH retry, interrupted transfer, graceful restart and crash recovery, cancel, remote cleanup, retention rules, re-verify and restore test, API authorization and download, container rebuild without losing backups, recovery without Backup Center, secret redaction, connection-test job, unknown host key for API-created sources, tunnel mode, write-freeze hooks, webhook notifications with de-duplication, and scheduled runs surviving a scheduler restart. The frontend is built into the `frontend` image (`npm ci && npm run build`, no host Node needed) and has Vitest component tests; its Playwright specs run against mocked API responses and are not run against the real backend (see `frontend/README.md`).

Limitations to know before relying on it:

* **Direct production restore is not implemented.** It is disabled by default (API 403) and returns 501 even when `BC_ALLOW_PRODUCTION_RESTORE=true`. Recovery means export plus a manual procedure.
* The restore test does not validate roles, ownership, privileges or application recovery; see [docs/RESTORE_GUIDE.md](docs/RESTORE_GUIDE.md).
* Passphrase-protected SSH private keys are not supported. A forced SSH command is not possible; the account must be restricted by other means ([docs/SSH_SETUP.md](docs/SSH_SETUP.md)).
* The production host needs GNU coreutils/findutils (`sha256sum`, `xargs -0 -r`, `stat -c`), `nice`, `rsync`, a POSIX login shell, and either native PostgreSQL client tools or Docker (modes `host`/`docker`); `tunnel` mode needs SSH TCP forwarding instead of remote PostgreSQL tools.
* In `tunnel` mode the "source" checksum is computed on the local copy of the dump, so transfer is not independently checksummed.
* The worker image has PostgreSQL clients 15 to 18; set `RESTORE_PG_MAJOR` to at least your highest source major (default 17). `restore-db` includes only PostgreSQL contrib extensions unless you set `RESTORE_DB_EXTRA_PACKAGES`.
* Single-host deployment with SQLite: no high availability, no network filesystem for `data/`. The metadata database is not part of any snapshot; back it up separately. `admin rebuild-index` restores the snapshot index from disk, but job history, audit log, users and notification settings cannot be rebuilt.
* Offsite S3 replication is optional and disabled by default; live AWS and ParsPack validation is pending. No repository is described as immutable without verified Object Lock and retention ([docs/OFFSITE_STORAGE.md](docs/OFFSITE_STORAGE.md)). Escrow the offsite key away from this host.
* Databases are dumped sequentially and are not mutually consistent; directory copies are best-effort unless you provide a freeze/snapshot hook, which is trusted, not verified.
* TLS and the reverse proxy are the operator's job; the UI is published on loopback only (127.0.0.1).
* The api container can read UI-uploaded secrets (SSH keys, passwords) under `data/secrets` and holds the restic password and signing key; use file-based secrets in `secrets/sources/` (worker only) for stronger separation ([docs/SECURITY.md](docs/SECURITY.md#3-secret-handling)).
* Email and Telegram notification providers are implemented but untested against real services; only the generic webhook is exercised (by the integration tests). Email supports STARTTLS, not implicit TLS.
* Quarantined artifacts are never removed automatically: the scheduler's cleanup removes only expired staging job trees. Purge quarantine manually ([docs/STORAGE_CONFIGURATION.md](docs/STORAGE_CONFIGURATION.md#8-quarantine)).
* Maintenance jobs (repository check, retention, export, verify) occupy a source like a backup; a due scheduled backup is deferred until they finish (up to the 6 h misfire grace).
* No API tokens or SSO; the API uses session cookies with a CSRF header.

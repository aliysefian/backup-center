# Installation

This guide takes a clean Linux host to a running Backup Center, and then shows the demo stack. For hardening and TLS see [PRODUCTION_SETUP.md](PRODUCTION_SETUP.md).

## 1. Prerequisites

| Requirement | Notes |
| --- | --- |
| Linux host | 64-bit; the images are built for amd64 or arm64 (the restic download is checksum-pinned for both) |
| Docker Engine with Compose v2 | commands below use `docker compose` |
| Internet access during `--build` | the backend image downloads PostgreSQL client packages (PGDG) and a pinned restic release |
| `bash`, `stat`, `df`, `mountpoint` | used by `infrastructure/scripts/init-storage.sh` |
| Disk space | see [STORAGE_CONFIGURATION.md](STORAGE_CONFIGURATION.md); a dedicated disk is strongly recommended |
| Network path to each production server | SSH (default port 22) from the host running the containers |
| Accurate clock (NTP) | schedules, leases and session expiry use wall-clock time |

The invoking user must be allowed to run `docker`. The containers run as an unprivileged uid (`BC_UID:BC_GID`), not root.

## 2. Get the code and configure `.env`

```bash
cd /opt            # any location
# copy or clone the repository here, then:
cd backup-center
cp .env.example .env
$EDITOR .env
```

Variables read by `docker-compose.yml` (all in `.env.example`):

| Variable | Default | Meaning |
| --- | --- | --- |
| `BACKUP_ROOT` | `/srv/backup-center` | Host directory holding all persistent data. Required; Compose refuses to start without it. Absolute path. |
| `APP_PORT` | `8080` | Published port of the web UI |
| `APP_TIMEZONE` | `Asia/Tehran` | `BC_TIMEZONE`: timestamps in snapshot paths and retention day boundaries |
| `BACKUP_SCHEDULE`, `BACKUP_RETENTION_*`, `APP_TIMEZONE` | `03:00`, 14/8/12/2, `Asia/Tehran` | Passed as `BC_BACKUP_SCHEDULE`, `BC_RETENTION_*`, `BC_TIMEZONE`. They are the defaults for any YAML or API source that omits `schedule.times`, `schedule.timezone` or `retention.*`; values written in a source always win. (The Settings "defaults" form is only stored as UI prefill and is not applied server-side.) |
| `BC_REQUIRE_SETUP_FOR_PROTECTED`, `BC_MAINTENANCE_WINDOW`, `BC_HEARTBEAT_URL`, `BC_METADATA_BACKUP_DIR` (+ `_KEEP`, `_INTERVAL_HOURS`, `_OFFSITE`) | unset | Optional. Window for prune/repository checks (`01:00-05:00`); an https dead-man's-switch URL pinged while scheduler and worker are alive; opt-in encrypted metadata backups. See OPERATIONS_RUNBOOK and DISASTER_RECOVERY. |
| `MAX_PARALLEL_JOBS` | `1` | `BC_MAX_PARALLEL_JOBS` |
| `BACKUP_RETRY_ATTEMPTS` | `3` | `BC_RETRY_ATTEMPTS` |
| `RESTORE_TEST_ENABLED` | `true` | `BC_RESTORE_TEST_ENABLED`; when false restores are not tested and jobs end with warnings |
| `STORAGE_MODE` | `restic` | `restic` or `filesystem` |
| `BC_UID`, `BC_GID` | `1000` | uid/gid of all application containers; must own `BACKUP_ROOT`. `init-storage.sh` writes these. Used as build args: rebuild after changing. |
| `COOKIE_SECURE` | `false` | set `true` when the UI is served over HTTPS |
| `API_MEM_LIMIT`, `WORKER_MEM_LIMIT`, `WORKER_CPUS`, `RESTORE_DB_MEM_LIMIT`, `RESTORE_DB_CPUS` | see file | container limits |

Further variables in `.env.example`: `RESTORE_PG_MAJOR` (restore-db PostgreSQL major, default 17), `RESTORE_DB_EXTRA_PACKAGES` (extra apt packages for the restore-db image, passed as build arg `EXTRA_PACKAGES`), `RESTORE_DB_TMPFS` (size of the restore-db tmpfs, default `4g`) and `REQUIRE_MOUNTPOINT` (read by `init-storage.sh`; `true` aborts unless `BACKUP_ROOT` is a mount point, see below).

Other `BC_*` settings (for example `BC_MIN_FREE_BYTES`, `BC_FAILED_STAGING_DAYS`) are not wired through Compose; see [PRODUCTION_SETUP.md](PRODUCTION_SETUP.md#6-changing-settings-not-exposed-in-env).

## 3. Prepare storage and generate secrets

If `BACKUP_ROOT` is a dedicated disk, mount it first (see [STORAGE_CONFIGURATION.md](STORAGE_CONFIGURATION.md)) and add `REQUIRE_MOUNTPOINT=true` to `.env`.

```bash
./infrastructure/scripts/init-storage.sh      # or: make init
```

The script is idempotent and never overwrites existing data or secrets. It:

1. creates `.env` from `.env.example` if missing and sources it;
2. refuses a relative `BACKUP_ROOT` or `/`; refuses to run if `BC_UID` differs from your uid unless you run it as root;
3. with `REQUIRE_MOUNTPOINT=true`, aborts unless `BACKUP_ROOT` is a mount point;
4. creates `data staging verified quarantine repositories logs exports recovery` under `BACKUP_ROOT`, mode `0700`, owned by `BC_UID`, each with a `.backup-center-marker` file;
5. verifies `staging` and `verified` are on the same filesystem;
6. creates `./secrets/` (mode `0700`) with `restic_password`, `manifest_signing_key` and `restore_db_password` (48 random characters each, mode `0600`) and `./secrets/sources/`;
7. writes `BC_UID` and `BC_GID` into `.env` and prints free space.

Secrets deliberately live in `./secrets` (outside `BACKUP_ROOT`) so they are not part of the data tree.

**Escrow the secrets now.** If `secrets/restic_password` is lost the restic repositories are unrecoverable. Store `restic_password` and `manifest_signing_key` somewhere that is not this server (password manager, safe). See [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#2-secrets-to-escrow).

## 4. Describe your first source (optional here, can be done in the UI)

Sources can be seeded from YAML or created later in the UI (Sources, Add source). To seed:

```bash
cp config/backup.example.yaml config/backup.yaml
$EDITOR config/backup.yaml
```

Put credentials for YAML-defined sources into `./secrets/sources/` (mounted read-only into the worker at `/run/secrets/sources/`):

```
secrets/sources/production_ssh_key      # private key, no passphrase, mode 0600
secrets/sources/known_hosts             # verified host key lines, mode 0600
secrets/sources/postgres_password       # PostgreSQL password, mode 0600
```

These files must be readable by `BC_UID` (default: your uid). How to create the SSH account, the key and `known_hosts` safely: [SSH_SETUP.md](SSH_SETUP.md). PostgreSQL role and modes: [POSTGRESQL_SETUP.md](POSTGRESQL_SETUP.md). Full field reference: [BACKUP_CONFIGURATION.md](BACKUP_CONFIGURATION.md).

Validate the schema before starting:

```bash
docker compose run --rm --no-deps init backup-center config validate /app/config/backup.yaml
```

The `init` container does not mount `secrets/sources`, so its "private key / known_hosts not found" warnings are expected there; run `docker compose exec worker backup-center config validate` (or `preflight`) after the stack is up for the real check.

Seeding happens in the `init` service on every start but only inserts sources whose `id` does not exist yet. Changing the YAML later does not modify an existing source; use `docker compose exec worker backup-center config import --overwrite` (see [OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md)). An invalid `config/backup.yaml` makes `init` fail, so nothing else starts.

## 5. Build and start

```bash
docker compose up -d --build      # or: make up (runs init-storage.sh first)
docker compose ps
docker compose logs init
```

Start order: `init` (runs migrations, creates the admin, imports the YAML, checks storage; then exits 0), `restore-db` (must be healthy), then `api`, `worker`, `scheduler`, `frontend`. Logs are JSON on stdout (`docker compose logs api worker scheduler`).

Open `http://127.0.0.1:8080/` on the host (the UI is published on loopback only; for another machine use an SSH tunnel or a host reverse proxy). If `init` exits with `storage not ready`, markers are missing or the disk is not mounted: run `./infrastructure/scripts/init-storage.sh` (containers never create markers).

## 6. First administrator

On the very first start (no users exist) `init` creates user `admin` with a random password and writes it to the host:

```bash
cat "$BACKUP_ROOT/data/initial_admin_password"
```

The file (mode `0600`, owned by `BC_UID`) contains `username: admin` and `password: ...`. Log in; the account is flagged `must_change_password`, so every API call except `change-password`, `me` and `logout` is rejected with 403 until you choose a new password (minimum 12 characters). Changing the password revokes other sessions. Afterwards delete the file:

```bash
rm "$BACKUP_ROOT/data/initial_admin_password"
```

The file is only written when the `users` table is empty, so it is not recreated on later starts. If all admin access is lost, create another admin:

```bash
docker compose exec worker backup-center admin create-user rescue --role admin
```

(prompts for a password of at least 12 characters).

## 7. Verify the installation

```bash
curl -s localhost:8080/api/v1/health            # {"status":"ok",...}
curl -s localhost:8080/api/v1/readiness         # {"ready":true,"checks":{"database":true,"storage":true}}
docker compose exec worker backup-center preflight --local-only
docker compose exec worker backup-center preflight          # also SSH, database and directory checks per source
docker compose exec worker backup-center status
```

Run a first backup (a new source's first scheduled run is the next occurrence of its schedule time):

```bash
docker compose exec worker backup-center run --source production-01
```

The command waits and follows the job log. Exit code 0 means `COMPLETED` or `COMPLETED_WITH_WARNINGS`.

## 8. TLS and reverse proxy

Terminate TLS in a reverse proxy in front of port 8080, then set `COOKIE_SECURE=true` and re-run `docker compose up -d`. Ready-to-use configuration is in [PRODUCTION_SETUP.md](PRODUCTION_SETUP.md#2-tls-and-reverse-proxy). With `COOKIE_SECURE=true` over plain HTTP the browser discards the session cookie and login appears to do nothing.

## 9. The demo stack

The demo adds a simulated production server (`demo-prod`: sshd, PostgreSQL 16 with `bookdb` and `bookdb_new`, media files, an existing-backups directory) and test-only credentials. Never use its keys or passwords elsewhere.

```bash
./infrastructure/scripts/init-storage.sh
./infrastructure/demo/setup-demo.sh          # generates TEST-ONLY SSH keys, host key, DB password in secrets/
docker compose -f docker-compose.yml -f docker-compose.demo.yml up -d --build
# or: make demo
```

What the overlay changes:

* adds the `demo-prod` service on the `egress` network (its data is on tmpfs and re-seeded on rebuild);
* `init` seeds sources from `config/backup.demo.yaml` and sets `BC_DEMO_MODE=true`;
* worker and scheduler get short retry and lease timings (`BC_RETRY_BASE_SECONDS=5`, `BC_LEASE_SECONDS=30`, `BC_HEARTBEAT_SECONDS=5`);
* demo mode enables one-shot fault injection read from `BACKUP_ROOT/data/demo_fault`.

Login uses the same `initial_admin_password` mechanism as production. Then:

```bash
docker compose -f docker-compose.yml -f docker-compose.demo.yml exec worker backup-center run --source production-01
```

Fault injection (demo mode only; the file content selects the fault and is consumed by the next job that reaches it):

| Content of `data/demo_fault` | Effect |
| --- | --- |
| `corrupt_dump` | flips a byte in the first database dump after transfer; job ends `QUARANTINED` (`checksum_mismatch`) |
| `corrupt_media` | flips a byte in one mirrored media file; `QUARANTINED` |
| `restore_fail` | adds a non-existent required table to the restore test; `QUARANTINED` (`restore_failed`) |
| `low_disk` | pretends a huge free-space requirement; `FAILED` in preflight |

```bash
echo corrupt_dump > "$BACKUP_ROOT/data/demo_fault"
rm -f "$BACKUP_ROOT/data/demo_fault"     # clear an unused fault
```

`make demo-down` stops the demo; `make demo-reset` stops it and deletes the data under `BACKUP_ROOT` (it asks first; use only on a demo installation). The integration suite (`make integration`, `tests/integration/test_demo_stack.py` and `test_demo_features.py`) drives this stack.

## 10. Stopping, restarting, removing

```bash
docker compose stop                 # keep everything
docker compose down                 # remove containers and networks; data in BACKUP_ROOT is untouched
```

All persistent data is under `BACKUP_ROOT` (bind mounts, no named volumes) plus `./secrets` and `./config`. Removing containers or images never deletes backups. Updating: [OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md#upgrading).

# Production setup checklist

Hardening and deployment guidance on top of [INSTALLATION.md](INSTALLATION.md). Each item states what the code or compose file actually does.

## 1. Host and storage

| Item | Action |
| --- | --- |
| Dedicated backup disk | Mount it at `BACKUP_ROOT` ([STORAGE_CONFIGURATION.md](STORAGE_CONFIGURATION.md)). Local filesystem only: the SQLite metadata database does not support network filesystems. |
| Mount before Docker | Make Docker wait for the mount so containers never start against an empty mountpoint (systemd drop-in below). |
| `REQUIRE_MOUNTPOINT=true` | Set it in `.env` (it is listed in `.env.example`) before running `init-storage.sh`. |
| Full-disk encryption | Recommended (LUKS). restic encrypts repositories, but `staging/_mirror/` holds a plaintext mirror of every synced directory, `data/` holds the metadata DB and uploaded keys, and `verified/` holds manifests with file names. |
| Time | Run NTP/chrony; schedules, leases and sessions use the clock. |
| Resources | Defaults: worker 2 GiB / 2 CPUs, api 512 MiB, restore-db 2 GiB / 2 CPUs with a 4 GiB tmpfs. A restored database must fit in `RESTORE_DB_TMPFS`; tmpfs is memory-backed and normally counts against the container memory limit, so raise `RESTORE_DB_MEM_LIMIT` together with `RESTORE_DB_TMPFS` for large databases. |

Docker should start after the disk is mounted:

```ini
# /etc/systemd/system/docker.service.d/backup-mount.conf
[Unit]
RequiresMountsFor=/srv/backup-center
```

```bash
sudo systemctl daemon-reload
```

Containers use `restart: unless-stopped`, so the stack comes back after a reboot without further units.

## 2. TLS and reverse proxy

The bundled nginx listens on plain HTTP `:8080`. Recommended: terminate TLS on the host (or an existing proxy) and forward to it.

Set in `.env`:

```
COOKIE_SECURE=true
```

then `docker compose up -d`. This adds the `Secure` flag to the `bc_session` cookie.

Example host nginx (certificate paths are yours):

```nginx
server {
    listen 443 ssl http2;
    server_name backup.example.com;
    ssl_certificate     /etc/letsencrypt/live/backup.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/backup.example.com/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    add_header Strict-Transport-Security "max-age=31536000" always;

    client_max_body_size 1m;

    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Forwarded-Proto $scheme;
        proxy_set_header Connection "";
        proxy_buffering off;          # Server-Sent Events and streamed downloads
        proxy_read_timeout 1h;
    }
}
server { listen 80; server_name backup.example.com; return 301 https://$host$request_uri; }
```

Caddy equivalent:

```
backup.example.com {
    reverse_proxy 127.0.0.1:8080 {
        flush_interval -1
    }
}
```

Notes:

* The bundled nginx **overwrites** `X-Forwarded-For` with the address it sees (clients cannot spoof it). Behind another reverse proxy that address is the proxy's, so configure `set_real_ip_from` / `real_ip_header` in `infrastructure/nginx/nginx.conf` (commented example inside) to make nginx, its `limit_req` (10 requests/minute, burst 5) and the application's per-IP login counter see the real client; the per-username counter is unaffected either way.
* `infrastructure/nginx/tls.conf.example` describes native TLS in the bundled nginx. That image bakes `nginx.conf` in at build time and Compose mounts no certificates, so it needs a custom build and an edited compose file; a reverse proxy is simpler.
* `/api/v1/metrics` returns 404 through the bundled nginx on purpose (see [OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md#monitoring)).

### Port binding

The UI port is published on `APP_BIND:APP_PORT`; the default `APP_BIND=127.0.0.1` means loopback only, which is what you want behind a host reverse proxy. Set `APP_BIND=0.0.0.0` (or a specific interface address) only if clients connect directly, and then firewall it. Docker-published ports can bypass some host firewall setups (they are inserted into the `DOCKER` chain); verify from another machine with `curl` or `nmap`.

The bundled nginx sets `X-Forwarded-For` to the peer address it sees (it never appends client-supplied values). Behind another proxy, enable the `set_real_ip_from` / `real_ip_header` block in `nginx.conf` so the application's login rate limit sees the real client address.

## 3. Accounts and access

* The first admin password is random and must be changed at first login; delete `data/initial_admin_password` afterwards.
* Create one named account per person (Settings, Users). Roles: `viewer`, `operator`, `admin` ([SECURITY.md](SECURITY.md#4-rbac-matrix)). Most people need `viewer` or `operator`.
* Passwords: minimum 12 characters; Argon2id hashing; 5 failed attempts per 15 minutes per address and per username lock out further attempts for the window.
* There are no API tokens: automation must log in with a user and send the session cookie and `X-CSRF-Token`.

## 4. Production server side

Do this per production server before adding the source:

1. Dedicated unprivileged SSH user, key restrictions, verified host key: [SSH_SETUP.md](SSH_SETUP.md).
2. PostgreSQL role with `CONNECT` and `pg_read_all_data`, client tools at least as new as the server: [POSTGRESQL_SETUP.md](POSTGRESQL_SETUP.md).
3. Free space on the production server for the compressed dumps in `remote_tmp_dir` (default `/var/tmp`); dumps are written there per job (`bc-<job-id>`, mode 0700) and removed afterwards. In `tunnel` mode dumps stream to the backup server instead.

## 5. Settings in compose and `.env`

Sizing and behaviour you should decide before go-live:

| Decision | Setting | Notes |
| --- | --- | --- |
| Storage mode | `STORAGE_MODE` | `restic` (encrypted, deduplicated) is the default and the better-tested path; `filesystem` gives plain files. |
| Restore test | `RESTORE_TEST_ENABLED=true` | Keep enabled. Disabled means jobs finish with warnings and backups are not proven restorable. |
| Restore-db version | `RESTORE_PG_MAJOR` | Must be at least the highest PostgreSQL major you back up. |
| Restore-db extensions | `RESTORE_DB_EXTRA_PACKAGES` | See below. |
| Parallelism | `MAX_PARALLEL_JOBS` | Caps concurrently running jobs across worker processes. One worker process runs one job at a time. |
| Schedule and retention | per source | Set in each source's YAML or UI form. |

### Restore-db extensions

The restore-db image is the stock `postgres` image, which includes only the contrib extensions. If a production database uses others (PostGIS, pgvector, ...) the restore test fails with `required extensions not available on restore server`. Add packages in `.env` (wired as the build arg `EXTRA_PACKAGES` of the restore-db image) and rebuild:

```
RESTORE_DB_EXTRA_PACKAGES=postgresql-17-postgis-3 postgresql-17-pgvector
```

```bash
docker compose up -d --build restore-db
```

Package names depend on `RESTORE_PG_MAJOR`.

## 6. Changing settings not exposed in `.env`

`docker-compose.yml` passes a fixed list of `BC_*` variables. Other settings from `core/config.py` can be set with an override file; each service that uses the setting needs it.

| Setting | Default | Used by |
| --- | --- | --- |
| `BC_MIN_FREE_BYTES` | 5 GiB | worker (preflight), scheduler (alerts), api (dashboard) |
| `BC_MIN_FREE_PERCENT` | 5.0 | same |
| `BC_FAILED_STAGING_DAYS` | 7 | scheduler (cleanup of failed job trees) |
| `BC_FRESHNESS_HOURS` | 30 | scheduler (missing-backup alert), api (dashboard protection status) |
| `BC_MISFIRE_GRACE_SECONDS` | 21600 | scheduler |
| `BC_RESTORE_TIMEOUT_SECONDS` | 3600 | worker (`pg_restore` time limit) |
| `BC_LEASE_SECONDS`, `BC_HEARTBEAT_SECONDS`, `BC_RETRY_BASE_SECONDS` | 90, 15, 60 | worker, scheduler |
| `BC_SESSION_HOURS` | 12 | api |
| `BC_LOGIN_MAX_ATTEMPTS`, `BC_LOGIN_WINDOW_SECONDS` | 5, 900 | api |

```yaml
# docker-compose.override.yml
services:
  worker:
    environment:
      BC_MIN_FREE_BYTES: "21474836480"
  scheduler:
    environment:
      BC_MIN_FREE_BYTES: "21474836480"
      BC_FRESHNESS_HOURS: "26"
  api:
    environment:
      BC_MIN_FREE_BYTES: "21474836480"
      BC_FRESHNESS_HOURS: "26"
```

Do not set `BC_ALLOW_PRODUCTION_RESTORE`: even when true the API answers 501 for direct production restore (see [RESTORE_GUIDE.md](RESTORE_GUIDE.md#7-direct-production-restore-is-disabled)). Do not set `BC_REQUIRE_STORAGE_MARKERS=false`; it removes the missing-mount fail-safe.

## 7. Notifications

Configure in Settings, Notifications (admin). Providers: email (SMTP), Telegram, generic webhook. Use "send test". Details and the event list: [OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md#notifications). Notifications alone cannot detect a dead Backup Center; add the external check from the same section.

## 8. Protect the application state

* Back up the secrets (restic password, manifest signing key, source SSH keys and `known_hosts`) off the host: [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#2-secrets-to-escrow).
* Back up `data/metadata.db` on a schedule with `sqlite3 .backup` (cron example in [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#5-the-metadata-database)). It is not part of any snapshot.
* Copy repositories offsite (not built in): [DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#7-offsite-copies).

## 9. Go-live checklist

- [ ] `BACKUP_ROOT` is a dedicated mounted disk; `REQUIRE_MOUNTPOINT=true`; Docker waits for the mount
- [ ] `restic_password` and `manifest_signing_key` escrowed outside the host and tested by reading them back
- [ ] TLS in front, `COOKIE_SECURE=true`, port not exposed to untrusted networks
- [ ] `initial_admin_password` file deleted, personal accounts created
- [ ] SSH account is least-privilege, host key fingerprint verified out of band
- [ ] `backup-center preflight` passes for every source
- [ ] First manual backup completed; its restore test is `passed` in the Integrity page
- [ ] Notification test delivered; external dead-man's-switch check running
- [ ] `metadata.db` backup cron in place
- [ ] A restore drill from the exported files performed once ([RESTORE_GUIDE.md](RESTORE_GUIDE.md))
- [ ] The no-application recovery procedure rehearsed once on another machine ([DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#4-recovering-without-backup-center))

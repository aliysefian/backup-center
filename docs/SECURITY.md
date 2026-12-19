# Security

This document describes the security design as implemented, including its limits. Where a protection is weaker than it might appear, it says so.

## 1. Threat model

Assets: copies of production data (databases, files); credentials that can read production (SSH key, database password); the restic repository password; the manifest signing key; the metadata database (users, audit log).

| Threat | Mitigation | Residual risk |
| --- | --- | --- |
| Compromised **production** server tries to reach the backup server | pull-based design: production holds no credentials for the backup host and has no inbound path to it | a compromised production server can feed bad data into the next backup (poisoned or encrypted files); retention and several snapshots limit the damage, there is no immutability |
| Compromised **backup host** (root) | containers drop capabilities, but this is not a defence against host root | root can read keys, repositories and the signing key, delete backups and re-sign manifests; keep the escrowed secrets and an offsite copy elsewhere |
| Compromised **api** container / web vulnerability | read-only root FS, no capabilities, internal network, read-only mounts for backup data, no docker socket | the api container can read `data/` including `metadata.db` and any UI-uploaded SSH keys, the restic password and the signing key (section 3) |
| Stolen backup disk | restic encryption for repositories | `staging/_mirror` holds a plaintext copy of every synced directory; `data/` and `verified/` metadata are unencrypted. Use full-disk encryption |
| Network attacker on the UI path | TLS at the reverse proxy, `Secure` cookie, `SameSite=Strict`, CSRF header | the bundled nginx speaks plain HTTP; TLS is your responsibility ([PRODUCTION_SETUP.md](PRODUCTION_SETUP.md#2-tls-and-reverse-proxy)) |
| Man-in-the-middle to production | `StrictHostKeyChecking=yes` against a pinned `known_hosts`; changes fail without retry | first-trust depends on you verifying the fingerprint out of band ([SSH_SETUP.md](SSH_SETUP.md#5-host-key-trust-known_hosts)) |
| Malicious or mistaken user | RBAC (viewer/operator/admin), audit log | admins can run arbitrary commands on production through consistency hooks and can download any snapshot file |
| Command injection through configuration | argv-only subprocesses (no shell on the backup host), `shlex` quoting for remote commands, strict regex validation of hosts, user names, database names, paths and excludes, `extra="forbid"` models | hooks are intentionally arbitrary argv lists, controlled by admins |
| Path traversal / symlink escape | `safe_join`, rejection of `..`, absolute paths and escaping symlinks in mirrors; downloads only for files in the manifest index | |
| Secrets leaking through logs | redaction filter on logs, job events and notifications (passwords, tokens, private keys, URL credentials) | redaction is pattern based |
| Tampering with stored snapshots | HMAC-signed manifest, per-file SHA-256, restic integrity | the signing key is on the same host |
| Brute force | Argon2id, per-IP and per-username lockout, nginx `limit_req` | |

## 2. Authentication and sessions

* **Passwords**: Argon2id (argon2-cffi defaults), minimum length 12 characters. Unknown usernames take the same time as wrong passwords (dummy hash).
* **Initial administrator**: created by the `init` service only when no user exists. A random password (`secrets.token_urlsafe(18)`) is written to `BACKUP_ROOT/data/initial_admin_password` (mode 0600). The account has `must_change_password`: every API call except `/auth/change-password`, `/auth/me` and `/auth/logout` returns 403 until it is changed. Delete the file after first login.
* **Users created by an admin** (UI or `PATCH /users`) also get `must_change_password`. Users created through the CLI `admin create-user` do not.
* **Session**: random 256-bit token in the cookie `bc_session` (`HttpOnly`, `SameSite=Strict`, `Secure` when `COOKIE_SECURE=true`, `Path=/`, lifetime `BC_SESSION_HOURS`, default 12). The database stores only the SHA-256 of the token. Logout deletes the session; changing a password revokes the user's other sessions; deactivating a user deletes all of their sessions.
* **CSRF**: login returns a per-session `csrf_token`. Every request other than GET/HEAD/OPTIONS must send it as `X-CSRF-Token` and is rejected with 403 otherwise. The SPA keeps it in memory only.
* **Login rate limiting**: failed attempts are recorded under `ip:<addr>` and `user:<name>`; when either has 5 failures (`BC_LOGIN_MAX_ATTEMPTS`) in 15 minutes (`BC_LOGIN_WINDOW_SECONDS`) logins are answered with 429 until the window passes. In addition nginx limits `/api/v1/auth/login` to 10 requests per minute per address with a burst of 5. nginx overwrites `X-Forwarded-For` with the peer address it sees (never appending client input), which the API uses for the per-IP key; behind another proxy configure nginx `set_real_ip_from`/`real_ip_header` so that key is the real client, otherwise the per-IP counter is shared by all users of that proxy while the per-username counter stays accurate. The scheduler purges expired sessions and old login attempts.
* No API tokens or SSO exist.

## 3. Secret handling

| Secret | Storage | Who can read it |
| --- | --- | --- |
| `restic_password`, `manifest_signing_key` | `./secrets/*` (host, outside `BACKUP_ROOT`), mounted as Compose secrets (`/run/secrets`) | init, api, worker (scheduler has none) |
| `restore_db_password` | `./secrets/restore_db_password` | worker, restore-db |
| SSH key / `known_hosts` / DB password of YAML-defined sources | `./secrets/sources/` mounted read-only at `/run/secrets/sources` | worker only |
| SSH key / `known_hosts` / DB password of UI-defined sources | `BACKUP_ROOT/data/secrets/<source-id>/` files, mode 0600 (directories 0700) | any container that mounts `data/` read-write: **api, worker, scheduler, init** |
| Notification secrets (SMTP password, Telegram token, webhook secret) | `data/secrets/_notify/`, mode 0600 | same |

**Write-only in the API, but not hidden from the api container.** Uploaded SSH keys, `known_hosts` and passwords can never be read back through the API: source responses carry only booleans (`private_key_present`, ...), client-supplied secret file paths are ignored on update, and for new sources only paths under `/run/secrets/sources` or `data/secrets` are accepted. However all application containers run as the same uid and the api container mounts `data/` read-write, so a compromise of the api process exposes every UI-uploaded key and `metadata.db`. If that matters to you, keep production credentials in `./secrets/sources/` (mounted into the worker only) and define sources in YAML (or reference those paths in the UI; they are accepted) instead of uploading keys.

The api container also holds the restic password (to stream downloads with `restic dump --no-lock`) and the signing key (to verify manifests).

Other rules:

* Private keys must be passphrase-less (passphrase-protected keys are rejected at upload: "private key could not be parsed").
* Database passwords travel over SSH stdin and, in tunnel mode, the environment of one local process; never argv ([POSTGRESQL_SETUP.md](POSTGRESQL_SETUP.md#5-password-handling)).
* Logs, job events and notification bodies go through a redactor. Do not rely on it for secrets you place in hook commands or exclude patterns.
* The restic password is one per installation; it cannot be recovered if lost ([DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#2-secrets-to-escrow)). Rotation uses restic keys ([OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md#rotating-the-restic-password)).

## 4. RBAC matrix

Roles are ordered viewer < operator < admin; each includes the rights of the lower ones.

| Capability | viewer | operator | admin |
| --- | :-: | :-: | :-: |
| Own session: login, logout, `me`, change own password | yes | yes | yes |
| Overview/dashboard, integrity, storage, schedules, settings (read), retention preview | yes | yes | yes |
| Sources list and details (configuration, secret-presence flags, health) | yes | yes | yes |
| Jobs list, details, logs, live events (SSE) | yes | yes | yes |
| Snapshots list, details, manifest, report, file tree, compare; recovery requests list | yes | yes | yes |
| Run backup, test connection, cancel job, retry job | no | yes | yes |
| Discover applications on a source's host (read-only job) | no | yes | yes |
| Pin/unpin snapshot, verify snapshot, restore-test snapshot, repository check | no | yes | yes |
| Recovery: validate, restore-test mode | no | yes | yes |
| Recovery: export; export endpoint; download a snapshot file | no | no | yes |
| Create/update/delete sources, discover host key, update schedules | no | no | yes |
| Apply retention | no | no | yes |
| Application restore verification (isolated restore on a separate host) | no | no | yes |
| Download or export secret-bearing artifacts (configuration archives): needs `acknowledge_sensitive`, audited | no | no | yes |
| Application dashboard, execution timeline, recovery readiness | yes | yes | yes |
| Infrastructure inventory, coverage, PostgreSQL instance details, backup groups and their runs (read) | yes | yes | yes |
| Run infrastructure discovery (read-only job), run a backup group, retry failed group components | no | yes | yes |
| Register/edit servers and their scheduling policy, exclude resources, create/edit/delete backup groups | no | no | yes |
| Read-only Backup Export: servers, export sources, published exports, coverage, migration state (read) | yes | yes | yes |
| Read-only Backup Export: discover exports, test the SFTP connection, import available exports, retry a failed download | no | yes | yes |
| Read-only Backup Export: register a server (generates its key pair), view the public key and install steps, scan and approve a host key, propose a configuration, create import sources, record migration statements | no | no | yes |
| Notification policy: read, change, send test | no | no | yes |
| Audit log | no | no | yes |
| Update global defaults | no | no | yes |
| Manage users (list, create, change role/active/password) | no | no | yes |

Unauthenticated endpoints: `GET /api/v1/health`, `GET /api/v1/readiness` and the login call. The OpenAPI document and Swagger UI (`/api/openapi.json`, `/api/docs`) and `/api/v1/metrics` are answered with 404 by the bundled nginx and are reachable only from the internal Docker network. `/api/v1/metrics` can additionally require a bearer token (`BC_METRICS_TOKEN_FILE`); without it, only network isolation protects it ([OPERATIONS_RUNBOOK.md](OPERATIONS_RUNBOOK.md#monitoring)). An admin cannot demote or disable themselves.

Application-aware (GitLab) sources require the SSH user to run Docker, which is root-equivalent on that host; see [APPLICATION_AWARE_BACKUP.md](APPLICATION_AWARE_BACKUP.md#11-permissions-and-security). Hooks are administrator-defined argv lists and are audited (`hook.execute`).

Viewers can see source configuration (hosts, user names, secret file paths, hook commands) but never secret contents.

## 5. Audit log

Table `audit_log`; viewable by admins (Activity, Audit log; `GET /api/v1/audit` with `action` prefix and `actor` filters). Each row has timestamp, actor, action, target, client address and a correlation id (also returned as `X-Correlation-ID`, and present in the JSON logs).

| Action | Recorded when |
| --- | --- |
| `auth.login`, `auth.login_failed`, `auth.logout`, `auth.change_password` | authentication events |
| `user.create`, `user.update` | user management (details exclude passwords) |
| `source.create`, `source.update`, `source.delete`, `source.test` | source lifecycle (update records whether secrets changed) |
| `schedule.update`, `settings.update`, `notifications.update` | configuration changes |
| `backup.run`, `job.cancel`, `job.retry` | job control |
| `snapshot.pin`, `snapshot.unpin`, `snapshot.verify`, `snapshot.export`, `snapshot.download` | snapshot operations |
| `recovery.export`, `recovery.restore_test` | Recovery center |
| `repository.check` | manual repository check |
| `retention.apply` (request) and `retention.delete` (one row per expired snapshot; the actor is the requesting user, or `scheduler` for automatic runs) | retention |

Scheduler-initiated jobs and automatic maintenance are visible as jobs (trigger `scheduled`) but are not audit rows except `retention.delete`.

## 6. Web tier hardening

Bundled nginx (`infrastructure/nginx/nginx.conf`, runs as the unprivileged nginx image, read-only root, tmpfs for temp):

* `server_tokens off`; `client_max_body_size 1m`.
* Headers: `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, `Content-Security-Policy: default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'`.
* `/api/v1/metrics` answers 404; login rate limited; SSE route unbuffered; static assets cached immutably.
* HSTS is not set by default (it belongs to your TLS terminator).

The API adds `X-Content-Type-Options`, `Referrer-Policy`, `Cache-Control: no-store` for JSON, and structured error bodies without stack traces.

## 7. Container hardening

From `docker-compose.yml`:

* `init`, `api`, `worker`, `scheduler`: non-root `BC_UID:BC_GID`, `read_only: true`, `cap_drop: [ALL]`, `no-new-privileges`, `/tmp` as tmpfs, memory limits.
* `frontend`: read-only, `cap_drop: ALL`, `no-new-privileges`.
* `restore-db`: `cap_drop: ALL` with only `CHOWN, SETUID, SETGID, DAC_OVERRIDE, FOWNER` added (needed by the postgres entrypoint), `no-new-privileges`; data on tmpfs; on an internal network with no published port.
* No service is `privileged`, none uses the host network or mounts the Docker socket, and no service except `frontend` publishes a port. Backup Center never needs to control Docker; the `docker` mode of the PostgreSQL provider runs `docker exec` on the **production** host through SSH.
* The demo overlay's `demo-prod` adds more capabilities and exists for testing only.

## 8. Network segmentation

| Service | Networks | Can reach |
| --- | --- | --- |
| frontend | edge, appnet | the api; the published port |
| api | appnet, egress | frontend (inbound), arbitrary outbound (used for `ssh-keyscan` host-key discovery and sending a test notification) |
| worker | egress, restorenet, core | production servers over SSH; notification providers (the worker sends job alerts); `restore-db` |
| scheduler | egress, core | notification providers (SMTP, Telegram, webhook) |
| init | core | nothing outside (no outbound) |
| restore-db | restorenet only | worker only; no route to production or the internet |

`appnet`, `core` and `restorenet` are `internal: true` (no outbound routing). `edge` and `egress` are normal bridge networks. Compose does not prevent the worker from reaching any address on `egress`; restrict outbound traffic with host firewall rules (production SSH hosts, SMTP, notification endpoints) if you need that.

## 9. Mounts per service (least privilege)

`rw` = read-write, `ro` = read-only. All paths below `BACKUP_ROOT` unless stated.

| Mount | init | api | worker | scheduler | restore-db | frontend |
| --- | :-: | :-: | :-: | :-: | :-: | :-: |
| `data/` | rw | rw | rw | rw | - | - |
| `staging/` | rw | ro | rw | rw (cleanup) | - | - |
| `verified/` | rw | ro | rw | ro | - | - |
| `quarantine/` | rw | ro | rw | ro | - | - |
| `repositories/` | rw | ro | rw | ro | - | - |
| `recovery/` | rw | ro | rw | ro | - | - |
| `logs/` | rw | rw | rw | rw | - | - |
| `./config` | ro | - | ro | - | - | - |
| `./secrets/sources` | - | - | ro | - | - | - |
| secret `restic_password` | yes | yes | yes | - | - | - |
| secret `manifest_signing_key` | yes | yes | yes | - | - | - |
| secret `restore_db_password` | - | - | yes | - | yes | - |
| tmpfs | `/tmp` | `/tmp` | `/tmp` | `/tmp` | data, `/tmp` | `/tmp` |

(The api never writes backup data, but `restic dump` uses a cache in `data/`; `recovery/.scratch` is written by the worker.)

## 10. Encrypted repositories

With `STORAGE_MODE=restic` each source gets its own restic repository encrypted and authenticated with keys derived from the shared password in `secrets/restic_password`. In `filesystem` mode nothing is encrypted at rest.

Plaintext on the backup disk regardless of mode: `staging/<source>/_mirror/` (a full mirror of each synced directory), transient job trees in `staging/`, quarantined trees, exports in `recovery/`, `verified/` metadata (file names, sizes, hashes), and `data/`. Use full-disk encryption if the disk can leave your control.

**Restic password recovery:** there is none. The password file is the only key unless you added additional restic keys (`restic key list`). Escrow it ([DISASTER_RECOVERY.md](DISASTER_RECOVERY.md#2-secrets-to-escrow)).

## 11. Production-side exposure

The SSH key lets Backup Center log in as the backup user and run the commands listed in [SSH_SETUP.md](SSH_SETUP.md). A forced command is not possible; restrict the account instead (unprivileged user, read-only access, `from=`, no forwarding/pty, firewall). In docker mode, and for any source with a `docker` section, the SSH user must be able to use Docker, which is equivalent to root on that host; prefer a dedicated host for such sources and limit the account (`from=`, no forwarding). Consistency hooks run as the SSH user and are set by admins only.

## 12. Known gaps

* No built-in TLS; no SSO/MFA; no API tokens.
* One uid for all application containers; separation relies on mounts, not on distinct accounts.
* `/api/v1/metrics`, `/api/docs`, `/api/openapi.json` have no application-level authentication unless `BC_METRICS_TOKEN_FILE` is set (metrics only); they rely on nginx returning 404 and on the internal network.
* Signing key and restic password live on the same host as the data.
* No immutable or offsite backups in the product.

## 13. Read-only Backup Export (connection mode)

The standard SSH mode gives Backup Center an unrestricted command channel to each production server: its key is as powerful as the account it logs in as. **Read-only Backup Export removes that channel**: the server makes its own backups with a local, root-owned toolkit and publishes finished ones into a chrooted directory that a shell-less account can read over `internal-sftp -R`. Backup Center holds a key that can only download. The controls are enforced on the production server (OpenSSH `ChrootDirectory`, forced read-only SFTP, `restrict`, root-owned files with no write permission for the account), so they remain in force if Backup Center and its keys are fully compromised. Residual risk (a stolen key can still download published exports; central storage is not protected by read-only SFTP) and the full threat model: [security/read-only-export-threat-model.md](security/read-only-export-threat-model.md). Operation: [READ_ONLY_EXPORT.md](READ_ONLY_EXPORT.md).

Backup Center's own side: no code path builds a remote command in this mode (the SSH client and rsync refuse; hooks are rejected by validation); host keys are pinned per source and a mismatch is a recorded security event, never retried and never replaced without an administrator typing the verified fingerprint; manifests are untrusted, bounded and validated; nothing on the remote side is ever deleted or modified by Backup Center. SSH keys are stored like all other secrets in Backup Center: 0600 files under the data directory, **not encrypted at rest**: protect the data volume accordingly.

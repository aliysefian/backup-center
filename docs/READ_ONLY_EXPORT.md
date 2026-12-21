# Read-only Backup Export

A connection mode in which **the production server makes its own backups and Backup Center only downloads the finished ones, over read-only SFTP**.
There is no command channel: a fully compromised Backup Center, including its SSH key, cannot run commands, reach Docker, read database credentials,
change or delete a file, or trigger a backup on the server. Design background: [audit](security/read-only-export-audit.md) and
[threat model](security/read-only-export-threat-model.md).

| | Standard SSH (existing) | Read-only Backup Export |
|---|---|---|
| Who generates the backup | Backup Center, by running commands on the server | The server itself, from its own systemd timers |
| Channel | `ssh user@host <command>` + rsync | SFTP only (`internal-sftp -R`, chrooted) |
| What a stolen Backup Center key allows | Whatever that account can do: commands, often Docker, often root-equivalent | Download the published exports. Nothing else |
| Credentials of the database | In Backup Center (write-only) | Only on the server (`/etc/backup-export/credentials`, root) |
| Schedule, scope, retention on the server | Decided centrally | Decided on the server; Backup Center cannot change them |
| Backup Center offline | Nothing is backed up | The server keeps generating; Backup Center imports what it missed |
| Docker discovery | Yes (remote commands) | No: only what the server publishes about itself |
| Fallback to SSH | n/a | **None**, ever |

A warning is shown wherever an unrestricted SSH connection is configured. Existing servers are never converted automatically.

```mermaid
flowchart LR
  subgraph PROD[Production server]
    direction TB
    TM[systemd timers] --> TK[backup-export producer<br/>root-owned, local config]
    TK --> ST[(private staging<br/>0700 root)]
    ST -->|validate, SHA-256, manifest, one rename| EX[(exports/<br/>root-owned, read-only)]
    CR[(credentials 0700 root)] --> TK
    SSHD[sshd: chroot + internal-sftp -R<br/>key restrict] --> EX
  end
  subgraph BC[Backup Center]
    DISC[discovery] --> DL[resumable download] --> V[verify] --> CAT[(one backup catalog<br/>restic, S3, retention)]
  end
  BC -->|read-only SFTP, pinned host key| SSHD
```

> **Task-oriented guides:** [start here](TUTORIAL_READ_ONLY_EXPORT.md) · [GitLab](TUTORIAL_GITLAB_READ_ONLY.md) · [PostgreSQL](TUTORIAL_POSTGRESQL_READ_ONLY.md) · [install](RO_INSTALL_TOOLKIT.md) · [configure](RO_CONFIGURE_SOURCES.md) · [scheduling](RO_SCHEDULING.md) · [troubleshooting](TROUBLESHOOTING_EXPORT.md). This page is the architecture and security model; the guides are the step-by-step procedures.

## 1. What you get, step by step (quick start)

> Prefer to be guided? The documentation website has an **Interactive setup guide** (type your values once, every command and the configuration update, progress is remembered) and a [written tutorial](TUTORIAL_READ_ONLY_EXPORT.md).

1. **Backup Center → Read-only Export → Register a server.** Give it a name, the address and (recommended) the address Backup Center connects from. A key pair is generated **for this server only**; the private key stays in Backup Center.
2. **Get the toolkit** (build it with `bash tools/backup-export/release.sh dist` from a reviewed checkout, or download the release `export-v<version>` once one is published; see [section 16](#16-upgrade-and-rollback)), **then on the production server** (as an administrator) verify it and install it with the public key:
   ```bash
   sha256sum -c backup-export-1.1.0.tar.gz.sha256
   tar xzf backup-export-1.1.0.tar.gz && cd backup-export-1.1.0
   sudo ./install.sh --pubkey-file /tmp/backup-center.pub --from-ip <BACKUP_CENTER_IP>
   ```
3. **Edit `/etc/backup-export/config.yaml`** (the wizard proposes one; you review it) and put database passwords in `/etc/backup-export/credentials/<name>` (root, mode 0600). Then `sudo backup-export validate-config`.
4. **Run one export by hand:** `sudo backup-export run --source sport-db`, then `sudo backup-export list`.
5. **Schedule it:** `sudo backup-export render-systemd && sudo systemctl daemon-reload && sudo systemctl enable --now backup-export-sport-db.timer backup-export-retention.timer backup-export-status.timer`.
6. **Verify the security controls on the server:** `sudo backup-export doctor`. A successful SFTP login proves none of them.
7. **Approve the host key** in Backup Center: read `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the server and type that fingerprint into the wizard. A server is trusted only for exactly that key.
8. **Test SFTP, discover, create import sources, import the first backup.** Verify it (checksum and structure automatically; the isolated restore for PostgreSQL on request).

Nothing is scheduled by the installer. Nothing is stopped, restarted or recreated on the server.

## 2. Accounts and filesystem on the production server

Two identities, never the same:

* **Producer** (the toolkit, run by systemd as root): generates backups. Docker access is root-equivalent, so the toolkit is root-owned, reads only a root-owned local configuration, and accepts no input from Backup Center.
* **`backup-export`** (read-only export user): own primary group and no other group; no password (`*`); shell `/usr/sbin/nologin`; no sudo; not in `docker`; cannot read credentials or staging; cannot write anything.

```text
/etc/backup-export/                      root 0700   config.yaml (0600), credentials/ (0700)
/usr/local/libexec/backup-export/        root 0755   the toolkit (not writable by anyone else)
/etc/ssh/authorized_keys/backup-export   root 0644   restrict[,from="ADDR"] ssh-ed25519 ...
/var/lib/backup-export/                  root 0755
├── private-staging/                     root 0700   generation happens here; never reachable through SFTP
├── state/                               root 0700   locks, last-run state
└── sftp-root/                           root:backup-export 0750   the ChrootDirectory
    └── exports/                         root:backup-export 0750   what SFTP shows (directories 0750, files 0640)
        ├── postgresql/<source>/<export-id>/{*.dump, globals.sql, manifest.json, checksums.sha256}
        ├── gitlab/<source>/<export-id>/...
        ├── files/<source>/<export-id>/...
        └── status/{inventory,schedules,health}.json
```

The export tree is readable by **root and the `backup-export` group only**: no other local user, service or container on the production host can read the dumps, role hashes or `gitlab-secrets.json` (the doctor fails if "other" has any access). OpenSSH requires every component of a chroot path to be root-owned and not group/other **writable**; group *read* is fine. The installer checks it and refuses otherwise. Staging and exports must be on the same filesystem (one atomic `rename`); this is checked at install time and at every publication.

## 3. OpenSSH configuration

Installed as `/etc/ssh/sshd_config.d/50-backup-export.conf`; it affects only that account. Administrator access is untouched.

```text
Match User backup-export
    AuthenticationMethods publickey
    PasswordAuthentication no
    KbdInteractiveAuthentication no
    AuthorizedKeysFile /etc/ssh/authorized_keys/%u
    ChrootDirectory /var/lib/backup-export/sftp-root
    ForceCommand internal-sftp -R -d /exports
    PermitTTY no
    PermitTunnel no
    PermitUserRC no
    AllowAgentForwarding no
    AllowTcpForwarding no
    X11Forwarding no
    DisableForwarding yes
    MaxSessions 4
Match all
```

* **Two independent layers.** `internal-sftp -R` makes the SFTP server read-only; the export tree is also root-owned with no write permission for the account. The test suite runs a second sshd **without** `-R` to prove the filesystem layer holds on its own.
* The installer validates with `sshd -t`, **restores the previous state and does not reload** if validation fails, and checks with `sshd -T -C user=backup-export,...` that the forced command is really `internal-sftp -R` (another `Match` block could override it).
* `restrict` in `authorized_keys` disables PTY, forwarding and agent. `from="ADDR"` pins the key to Backup Center's address (recommended).
* Resource limits of SFTP itself: `MaxSessions 4` here; set `MaxStartups` and your firewall/QoS limits for the SSH port; use the **bandwidth limit** of the server policy in Backup Center for transfers.
* Tested with OpenSSH 9.6 (Ubuntu 24.04). The directives used exist since OpenSSH 7.4 and `Include` since 8.2, so Debian 11/12 and Ubuntu 22.04 should work, but they were not tested.

**Rollback:** `sudo ./uninstall.sh` removes the key first (nobody can log in), then the drop-in, validates and reloads sshd, and **keeps your exports and configuration**. Or by hand: `rm /etc/ssh/sshd_config.d/50-backup-export.conf /etc/ssh/authorized_keys/backup-export && sshd -t && systemctl reload ssh`.

## 4. The toolkit configuration (`/etc/backup-export/config.yaml`)

Strictly validated (unknown keys are errors). Only a production administrator edits it; Backup Center can only *propose* one.

```yaml
version: 1
server_id: production-01                  # must match the server id in Backup Center
postgresql:
  instances:
    - id: sport-db                        # stable id: names the export directory and the source in Backup Center
      deployment: docker-compose          # or docker (with `container:`)
      project: sport-production
      service: postgres
      username: backup_user               # a dedicated role, not a superuser (pg_read_all_data is enough)
      databases: [sport]                  # explicit: nothing is ever included automatically
      globals_backup: true                # pg_dumpall --globals-only (no role password hashes unless globals_role_passwords)
      credential_ref: sport-backup        # /etc/backup-export/credentials/sport-backup; omit for trust/peer authentication
      host: 10.0.0.5                      # optional: TCP instead of the container's local socket (needed to exercise password auth)
      schedule: {on_calendar: "*-*-* 00/6:00:00", jitter_seconds: 300, expected_interval_hours: 6}
gitlab:
  instances:
    - {id: gitlab-production, enabled: false, deployment: docker-compose, project: gitlab, service: gitlab, config_files: [/etc/gitlab/gitlab.rb], include_secrets: false}
files:
  sources:
    - {id: sport-media, path: /opt/sport/media}
retention: {minimum_age_hours: 72, keep_last_successful: 3}      # LOCAL retention (section 9)
limits: {max_concurrent_backups: 1, min_free_disk_percent: 20, max_staging_bytes: 107374182400, max_execution_minutes: 180}
encryption: {enabled: false, age_recipients: []}                # section 10
```

Containers are found by their Compose labels (`com.docker.compose.project` / `.service`), never by parsing the Compose file, so multiple Compose projects and multi-file projects work. Several projects and instances are simply several entries.

## 5. How an export is generated and published

```mermaid
sequenceDiagram
  participant T as systemd timer
  participant P as backup-export (root)
  participant D as Docker (local)
  participant S as private staging
  participant E as exports/ (read-only)
  T->>P: run --source sport-db (Persistent, jitter, TimeoutStartSec)
  P->>P: per-source lock + backup slot (flock), preflight (disk %, staging, storage pressure)
  loop each configured database
    P->>D: docker exec pg_dump --format=custom (password via environment NAME only)
    D-->>S: stream to .partial
    P->>D: docker exec pg_restore --list < dump (header, database name)
  end
  P->>D: pg_dumpall --globals-only --no-role-passwords
  P->>S: SHA-256 of every artifact, manifest.json, checksums.sha256, fsync
  P->>E: rename(staging/ID to exports/postgresql/sport-db/ID), atomic
  P->>E: status/*.json (atomic replace)
```

* **PostgreSQL:** `pg_dump --format=custom` per database, run **inside the container** (the client matches the server; a client older than the server is refused). Database names always travel as one quoted connection string and never through SQL or a shell; hostile names get a neutral file name (the manifest maps it back). The password is passed as an environment *name* (`docker exec -e PGPASSWORD`), never in an argument list, and never appears in the manifest, status or logs. PostgreSQL is not stopped or reconfigured, no superuser is created, the data directory is not copied. An empty database is a valid export. **If any configured database fails, nothing is published** (no half-complete "successful" export).
* **GitLab:** `gitlab-backup create BACKUP=<export-id>`; the archive is named after this run, so an older archive can never be picked up. `gitlab.rb` is collected from the configured list; `gitlab-secrets.json` only with `include_secrets: true` (then the artifact is marked sensitive). GitLab is not stopped. External object storage and the container registry are **not** in the native backup.
* **Files:** only the configured paths; symbolic links are kept only if they resolve inside the path; devices, sockets and FIFOs are skipped; an unreadable file **fails** the export. System secrets (`/etc/shadow`, SSH keys, Docker credentials, `/root`, the Docker socket) are refused at configuration time. A file export is a live copy and **not** application-consistent; a Docker volume that holds a live database must use the PostgreSQL provider.
* **Atomic publication:** everything is built in `private-staging/<export-id>/`; the directory is published with one `rename(2)` into `exports/`. A reader sees the complete export or nothing. An existing export is never overwritten. Files not listed in the manifest are never published. If `rename` across filesystems were possible it would be refused (`publish_cross_device`).
* **Manifest** (`manifest.json`, schema 1): export id, server id, source id, provider, `started_at`/`completed_at`, consistency (`DATABASE_LOGICAL`, `APPLICATION_NATIVE`, `LIVE_FILE_COPY`), artifacts (name, size, SHA-256, kind, required, sensitive, encrypted), provider metadata (versions, databases, extensions, recovery prerequisites), warnings, and the producer's own verification. No credentials. `checksums.sha256` works with `sha256sum -c`.

## 6. Local scheduling, limits and status

`backup-export render-systemd` writes one service+timer per enabled source plus daily retention and a 15-minute status refresh. The timers are `Persistent=true` with `RandomizedDelaySec`; the services are `Type=oneshot` with `TimeoutStartSec`, `NoNewPrivileges`, `ProtectSystem=strict`, `Nice=10`, `IOSchedulingClass=idle`. Enabling them is your explicit step. Backup Center cannot start, stop or change them.

* **Limits that are enforced:** one run per source at a time, `max_concurrent_backups` slots per server (default 1, `flock`), minimum free disk percent, maximum staging bytes, maximum execution time (every provider subprocess gets the remaining time of the deadline), and **storage pressure** (below).
* **Limits that are NOT claimed:** CPU and memory limits are not set. Processes started with `docker exec` run in the container's cgroup, not in the service's, so `Nice`/I/O class apply to the producer but not necessarily to `pg_dump`; this was not measured. Use container resource limits if that matters.
* **Status documents** (`exports/status/`): toolkit version, configured sources and providers, expected intervals, last start/success/failure with a **sanitized category** (never raw errors), available exports, local retention summary, export storage free %. Published atomically. They contain no credentials, environment, paths or logs.
* Backup Center keeps three things apart and never merges them: *what the server reported* (and when), *what Backup Center observed* (last successful SFTP connection), and *what was imported*. An unreachable server is **unknown**, never "failed".

## 7. Importing in Backup Center

```mermaid
flowchart TD
  A[scheduler: discovery interval] --> B[export_discovery job<br/>read-only SFTP listing]
  B --> C{new completed export?}
  C -- no --> Z[nothing to do]
  C -- yes --> D[read manifest, bounded size]
  D --> E{manifest valid, belongs to this source,<br/>server id matches?}
  E -- no --> R[catalog: rejected, never imported]
  E -- yes --> F[catalog: discovered, deduped by source + export id + manifest SHA-256]
  F --> G[import job: oldest first, one export per job]
  G --> H[download each artifact: partial file, reget, size must match manifest]
  H --> I[SHA-256 compare]
  I --> J[structure check: pg_restore --list / tar]
  J --> K[commit to the ONE backup catalog: restic or filesystem, then S3 replication, retention, verification]
  K --> L[catalog: imported + snapshot id]
```

* **Only SFTP `ls`, `get` and `reget` exist** in the client. It is built on the OpenSSH `sftp` binary with the same strict options as the SSH client (`StrictHostKeyChecking=yes`, a per-source known_hosts file, `BatchMode`, `IdentitiesOnly`). There is no code path that builds a remote command in this mode: the SSH client and rsync refuse (`ReadOnlyModeError`), and configuration validation rejects hooks.
* **Manifests are untrusted input.** Size-bounded; schema version, ids, timestamps, artifact names (plain file names only), sizes and checksums validated; `server_id`/`source_id`/`provider`/`export_id` must match what this source expects; nothing from a manifest is used as a path. A rejected manifest is never trusted again; a manifest that **changes** after it was first seen refuses the import.
* **Dedupe and idempotence:** `export_catalog` is unique per (source, export id); repeated discovery adds nothing; an export is imported exactly once. If the catalog row is lost, see [UPGRADE_NOTES](UPGRADE_NOTES.md).
* **Snapshots are dated by their data**, the time the producer completed the export, not the time of the import, so freshness, RPO and retention are correct after an outage.
* **Backlog:** after an outage every missed export is imported, oldest first, each as its own snapshot (`import_policy: latest_only` imports only the newest and marks the older ones skipped).
* Backup Center **never deletes or changes anything remote.** Remote cleanup does not exist in this mode.

### Interruptions and recovery

```mermaid
stateDiagram-v2
  [*] --> Discovered
  Discovered --> Importing: import job claims it
  Importing --> Importing: SFTP connection lost, resume the partial file with reget
  Importing --> Discovered: worker or Backup Center restarted (same job continues the same export)
  Importing --> Imported: all artifacts durably stored and verified
  Importing --> Failed: checksum mismatch twice, or the published export changed
  Importing --> Expired: the server removed it (its local retention) before the download finished
  Failed --> Discovered: administrator retries
  Discovered --> Rejected: invalid manifest (never retried)
```

* Resume uses `reget` on a partial file kept next to the job; the remote size must equal the manifest size before every attempt, and again after the download. If the remote file changed, the partial file is discarded and the import is refused: **bytes of different versions are never combined.**
* A host key mismatch is a **security event**: never retried, recorded, notified.
* An export that expired is reported as such; Backup Center never asks the server for a new one. Production generation is independent.

## 8. Coverage, groups and notifications

* The server page shows each configured export source with one of: **confirmed** (imported and fresh), **stale**, **unknown**, **failing (reported)**, **configured, not imported yet**, or **reported by the server with no import source**. Docker infrastructure is shown as **unknown**: discovery needs commands that this mode forbids.
* Backup Groups work unchanged: an export source is a normal source, and the group's run imports what is available. A group does **not** make separately scheduled components transactionally consistent.
* Events (deduplicated): `export_overdue` (published nothing, while Backup Center *could* look), `export_generation_failed` (the server *reported* a failure), `export_sftp_failed` (cannot look; says nothing about production), `export_hostkey_mismatch`, `export_discovered`, `export_import_failed` (exports waiting, not imported), `export_checksum_mismatch`, `export_expired`, `export_artifact_missing`, `export_storage_pressure` (reported by the server), `export_rpo_exceeded`; replication and restore verification reuse `offsite_replication_failed` and `app_restore_verification_failed`.

### Copying imported backups to S3

On the **source page** (Read-only Export → the server → the source) the card **Copy to S3 (offsite)** lists your repositories. Tick one: from then on every import of that source is copied to it (encrypted, read back and checked) as soon as it is committed. *Also copy the N backups already imported* queues the older ones after showing their count and size. Add the repository first under *Storage → Repositories* ([OFFSITE_STORAGE.md](OFFSITE_STORAGE.md)). The copy is made by Backup Center; the production server needs no S3 access or credentials. A failed copy never fails the import.

## 9. Local retention (independent of Backup Center)

`backup-export retention` (daily timer) deletes an export only if it is **both** older than `minimum_age_hours` **and** not among the newest `keep_last_successful` of its source. Backup Center cannot delete anything and its acknowledgements are never consulted (a compromised Backup Center could lie). If the protected exports alone exceed `max_export_bytes`, nothing protected is deleted: generation is **deferred** with the category `storage_pressure` and reported, instead of silently deleting.

The longest Backup Center outage the server tolerates is about `minimum_age_hours` (default 72 h), and more if you keep more exports (`keep_last_successful`), provided the disk holds them. Central retention (restic, offsite) is a separate policy.

## 10. Sensitive data and optional encryption

Read-only protects the server, **not the confidentiality of what is downloadable**: a stolen key can still download every published export. Mitigations: key pinning (`from=`), `restrict`, and optional encryption before publication with [age](https://age-encryption.org) (public-key, `age_recipients` only; keep the private key **off** Backup Center). If enabled, every artifact is encrypted, the checksum is of the ciphertext, and the toolkit fails closed if `age` is missing. Backup Center then verifies ciphertext integrity only and says so: structure and restore verification need your recovery key. Artifacts that contain secrets (`include_secrets`, role password hashes, `sensitive: true`) are marked in the manifest and subject to the existing acknowledged-export rules. Encryption was tested only with a stand-in for the `age` binary.

## 11. Verification levels of an imported backup

| Level | Check | Class |
|---|---|---|
| 1 | SHA-256 of every artifact against the manifest, after the download | CHECKSUM_VERIFIED |
| 2 | `pg_restore --list` (database identity, header), tar listing, GitLab `backup_information.yml` | STRUCTURE_VERIFIED |
| 4 (PostgreSQL) | isolated restore into `restore-db`, on request (databases only; roles are not part of it) | RESTORE_VERIFIED |

An encrypted export stays at CHECKSUM_VERIFIED. The producer's own checks are shown as *reported*, never trusted in place of these.

## 12. Manual recovery (PostgreSQL)

1. Get the snapshot (Recovery, or `restic restore`); sensitive artifacts need the acknowledgement.
2. On an **empty** target (never production first): `psql -f globals.sql` if present.
3. `pg_restore --exit-on-error --create -d postgres <database>.dump` (or `-d newdb`; `--jobs N` for large dumps).
4. Compare with the manifest (databases, extensions, sizes).

Logical dumps restore each database as of the start of its own dump: **no point-in-time recovery**, and **no cross-database consistency**.

## 13. Keys and access

* **Rotate a key:** register the replacement (a new key pair for the server), install its public key on the server (`install.sh --pubkey-file`, which replaces `/etc/ssh/authorized_keys/backup-export`), test, then delete the old one. There is one key per server, so rotation of one server never affects another.
* **Emergency revocation** (suspected Backup Center compromise), **on the server**: `sudo rm /etc/ssh/authorized_keys/backup-export` (takes effect for new connections immediately; existing sessions can be ended with `pkill -u backup-export`). Nothing on the server needs to change otherwise: the account could never modify anything. Restore access later with `install.sh --pubkey-file`.
* **Host key change:** a different host key is never trusted automatically. Verify on the server, then approve the new fingerprint with *replace* in the wizard (audited).
* A fully compromised Backup Center holds the private key. The restrictions above live on the production server and stay effective; what the key can still do is listed in the [threat model](security/read-only-export-threat-model.md) (download authorized exports).

## 14. Migrating from standard SSH

```mermaid
flowchart TD
  A[Existing standard-SSH server] --> B[Install the toolkit]
  B --> C[Configure local sources]
  C --> D[Install the restricted SFTP account]
  D --> E[Generate the first export locally]
  E --> F[Import and verify it]
  F --> G[Validate recovery readiness: a restore rehearsal]
  G --> H[Administrator approves the migration]
  H --> I[Disable the old central schedule]
  I --> J[Revoke the legacy SSH credentials ON THE SERVER]
  J --> K[security-complete]
```

The server page tracks these steps and says who vouches for each: *computed by Backup Center* (toolkit seen, first export imported, verification, legacy schedules disabled) or *administrator statement* (recovery validated, migration approved, legacy credentials revoked). **Backup Center cannot revoke or check the old access and does not claim to**: the migration is shown as **not security-complete** until you confirm the revocation, and while standard-SSH sources of the same host still have a schedule. Avoid duplicate generation during the migration: keep the old schedule disabled once the first verified import exists. Do not delete the old source until you are satisfied: its snapshots and history stay.

### Disabling the old way, retiring and deleting

* **Disable the old way:** on the server page, *Migration → Standard SSH sources on this host → Disable the old way* stops the schedule and the runs of that source (admin; refused while one of its jobs is running). Its snapshots, history and offsite copies stay, and *Enable again* undoes it. This does **not** revoke the old SSH access on the production server: do that there and confirm it in the checklist.
* **Retire** (server page): disables the connection source and every import source of the server and keeps all imported backups, the catalog and the history. Use it when you stop using the server but want its recovery points.
* **Delete** (server page): removes the registration, its import sources, the catalog, the finished connection-test and discovery jobs and the stored private key, so the id can be used again. It is refused while a job is running (wait or open the active job), while a source belongs to a backup group, and **while imported backups exist** (they are real recovery points: retire instead). Nothing is changed on the production server: remove the key there (`sudo rm /etc/ssh/authorized_keys/backup-export`, or `./uninstall.sh`).
* **"an Infrastructure server / a source with the id … already exists":** the id is taken, usually by the same host registered the old way or by an unfinished earlier setup. The message names what collides and suggests a free id (for example `prod1-ro`); the old registration keeps working under its own id.

## 15. Troubleshooting

| Symptom | Likely cause | Action |
|---|---|---|
| `sshd -t` rejects the install | Another config (Match block, missing Include) | The installer restored the previous state and did not reload; read its message |
| Wizard: "SFTP unreachable" | Network, firewall, `from=` pin | Says nothing about production; check the address pin and the port |
| "Host key mismatch" | Server reinstalled or an impersonation | Verify on the server before approving the new fingerprint |
| "the server rejected the export key" (the host key matched) | Wrong key in `/etc/ssh/authorized_keys/backup-export`, a `from=` address that is not the one the server sees (Docker/NAT), the account excluded by `AllowUsers`, sshd not reloaded | On the server: `ssh-keygen -lf /etc/ssh/authorized_keys/backup-export` must show the fingerprint of the Backup Center page; `sudo sshd -T -C user=backup-export,host=x,addr=<BC address> \| grep -Ei 'authorizedkeysfile\|allowusers\|forcecommand'`; `sudo journalctl -u ssh -n 40` names the reason. Test by temporarily removing the `from="…",` part |
| `publish_cross_mount` / `OSError: [Errno 18] Invalid cross-device link` during publication | The unit lists the export tree, staging and state as separate `ReadWritePaths`: systemd makes each one its own mount and `rename(2)` cannot cross mounts even on one disk (fixed in toolkit 1.0.1: one shared parent) | Update the toolkit (`./install.sh`), then `sudo backup-export render-systemd && sudo systemctl daemon-reload`. Quick fix on an affected server: set `ReadWritePaths=/var/lib/backup-export` (one path) in the `backup-export-*.service` files, then `daemon-reload` |
| Discovery sees no exports | No timer enabled / nothing run yet | `backup-export run --source ...`, `backup-export list`, `systemctl list-timers 'backup-export-*'` |
| Export `rejected` | Invalid manifest | Read the error code on the export row; fix the producer; the next export is a new id |
| Export `failed: export_changed` | A published file was modified on the server | Investigate the server; exports are immutable by design |
| Export `expired` | The server's local retention removed it before import | Raise `keep_last_successful` / `minimum_age_hours`, or import more often |
| `storage_pressure` on the server | Protected exports exceed `max_export_bytes` | Raise the limit or add disk; nothing protected is deleted |
| `pg_auth_failed` / `pg_insufficient_permissions` | Credential file / role privileges | See [PostgreSQL setup](POSTGRESQL_SETUP.md); reported by the server as a category |
| `doctor` FAIL | A control is not in place | Fix the line it names; re-run |

## 16. Upgrade and rollback

* **Toolkit:** unpack the new release and run `./install.sh` again (idempotent; your `config.yaml`, credentials and exports are untouched). Roll back by unpacking the previous release and running its `install.sh`.
* **Backup Center:** migration `0010` is additive ([UPGRADE_NOTES](UPGRADE_NOTES.md)); rollback is restoring the pre-upgrade metadata database. Disable or delete `export_import` sources before running an older image.
* **Uninstall:** `./uninstall.sh` (keeps exports and configuration); `--purge-user` removes the account; `--purge-data` asks you to type `DELETE`.
* **Release verification:** the package is reproducible (`release.sh` produces byte-identical output). The package is rebuilt from the repository by `bash tools/backup-export/release.sh dist`, or published as a GitHub Release by pushing a tag `export-v<version>` (workflow `release-export`; **it has not been run yet, so no release exists until you push such a tag**). Check `sha256sum -c`, and compare it with a build you made yourself; for stronger assurance sign it with your own OpenSSH key (`./release.sh dist --sign-key <key>`, verify with `ssh-keygen -Y verify`). There is no `curl | bash` installer.

## 17. Tested, and not tested

Tested here: the toolkit against real PostgreSQL 16 containers (several databases, hostile names, empty database, password authentication over TCP, concurrent writes) and a GitLab **stand-in**; the installer, doctor, uninstaller and every security claim of section 3 against a **real sshd** (OpenSSH 9.6, Ubuntu 24.04 container) using the actual restricted key; Backup Center importing through the real `sftp` binary, with a killed transfer resumed by `reget`, a host-key mismatch refused, and a Level-4 restore of an imported PostgreSQL export. **Not tested:** a real GitLab; real `age` encryption; execution of the timers under systemd (unit syntax is checked with `systemd-analyze verify`); other OpenSSH, Debian or Ubuntu versions; CPU/memory limits for Docker workloads; very large exports; the installer's `systemctl reload` path.

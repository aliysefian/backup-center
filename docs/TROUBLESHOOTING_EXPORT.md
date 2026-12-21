# Troubleshooting center: Read-only Backup Export

Organised by stage of the deployment. Search this page for an exact message (the global search also finds it). Every error the toolkit raises has a **stable code**; the CLI prints a link to the section with the same name: `backup-export: <source>: <code>: <message>  [<code>] … Details: …?section=<code>`.

Each entry says: what you see, what it means, likely causes, how to diagnose, the safe fix, what success looks like, whether to retry, and whether existing backup data is affected. **A failed run never publishes a partial export.**

General first steps, always safe:

```bash [PRODUCTION SERVER]
sudo backup-export doctor                         # grouped PASS / WARN / FAIL / SKIP with an action for each problem
sudo backup-export validate-config                # every source and whether it is enabled
sudo backup-export schedule                       # the real unit names
sudo journalctl -u backup-export-<source-id>.service -n 100 --no-pager
```

| Error | Area |
|---|---|
| [`disabled`](#disabled) | Configuration |
| [`unknown_source`](#unknown_source) | Configuration |
| [`config_invalid`](#config_invalid) | Configuration |
| [`source_missing`](#source_missing) | Filesystem |
| [`unsafe_source`](#unsafe_source) | Filesystem |
| [`unreadable_file`](#unreadable_file) | Filesystem |
| [`container_not_running`](#container_not_running) | Docker |
| [`compose_project_not_found`](#compose_project_not_found) | Docker |
| [`ambiguous_container`](#ambiguous_container) | Docker |
| [`docker_unavailable`](#docker_unavailable) | Docker |
| [`credential_missing`](#credential_missing) | Providers |
| [`credential_unsafe`](#credential_unsafe) | Providers |
| [`pg_auth_failed`](#pg_auth_failed) | Providers |
| [`pg_insufficient_permissions`](#pg_insufficient_permissions) | Providers |
| [`pg_database_missing`](#pg_database_missing) | Providers |
| [`pg_unreachable`](#pg_unreachable) | Providers |
| [`pg_client_too_old`](#pg_client_too_old) | Providers |
| [`pg_dump_failed`](#pg_dump_failed) | Providers |
| [`gitlab_backup_failed`](#gitlab_backup_failed) | Providers |
| [`config_capture_failed`](#config_capture_failed) | Providers |
| [`artifact_copy_failed`](#artifact_copy_failed) | Providers |
| [`artifact_missing`](#artifact_missing) | Providers |
| [`archive_invalid`](#archive_invalid) | Integrity |
| [`encryption_unavailable`](#encryption_unavailable) | Providers |
| [`encryption_failed`](#encryption_failed) | Providers |
| [`low_disk`](#low_disk) | Storage |
| [`staging_full`](#staging_full) | Storage |
| [`storage_pressure`](#storage_pressure) | Storage |
| [`busy`](#busy) | Concurrency |
| [`timeout`](#timeout) | Concurrency |
| [`publish_cross_mount`](#publish_cross_mount) | Publication |
| [`publish_cross_device`](#publish_cross_device) | Publication |
| [`publish_permission`](#publish_permission) | Publication |
| [`publish_exists`](#publish_exists) | Publication |
| [`publish_probe_failed`](#publish_probe_failed) | Publication |
| [`internal`](#internal) | Internal |
| [`privileged_account`](#privileged_account) | Installation |
| [`timer_unit_missing`](#timer_unit_missing) | systemd |
| [`service_failed`](#service_failed) | systemd |
| [`key_rejected`](#key_rejected) | SSH |
| [`hostkey_mismatch`](#hostkey_mismatch) | SSH security |
| [`sftp_unreachable`](#sftp_unreachable) | Networking |
| [`no_exports_discovered`](#no_exports_discovered) | Discovery |
| [`import_lagging`](#import_lagging) | Import |
| [`checksum_mismatch`](#checksum_mismatch) | Integrity |
| [`export_changed`](#export_changed) | Integrity |
| [`remote_artifact_expired`](#remote_artifact_expired) | Import |
| [`manifest_invalid`](#manifest_invalid) | Import |
| [`too_many_attempts`](#too_many_attempts) | Import |
| [`gitlab_version_mismatch`](#gitlab_version_mismatch) | Recovery |

## Configuration

### disabled

**You see:** `<source>: disabled: <source> is disabled in the local configuration` (exit 1)

**Meaning:** The source has `enabled: false` in `/etc/backup-export/config.yaml`. This is **not a failure**: nothing was attempted and nothing is recorded as failed. A disabled source gets no timer, and `run --all` skips it.

**Likely causes:**
* The example file ships GitLab as `enabled: false` until reviewed
* Someone disabled it on purpose

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo backup-export validate-config
grep -n -B3 'enabled:' /etc/backup-export/config.yaml
```

**Safe fix:** Set `enabled: true` for the source (or leave it off), then `sudo backup-export validate-config` and, for scheduling, `sudo backup-export render-systemd`.

**Success looks like:** `validate-config` lists the source as `enabled`; `run` starts.

**Retry needed:** Yes, after enabling. **Existing backup data affected:** None.

### unknown_source

**You see:** `unknown_source: '<id>' is not configured`

**Meaning:** The id you passed to `--source` (or to a unit name) is not in the configuration.

**Likely causes:**
* A typo
* The documentation or an old command used another id (the units are always named after the configured id)

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo backup-export validate-config   # lists every configured id
sudo backup-export schedule              # the exact unit names
```

**Safe fix:** Use an id printed by `validate-config`.

**Success looks like:** The command accepts the id.

**Retry needed:** Yes, with the right id. **Existing backup data affected:** None.

### config_invalid

**You see:** `configuration error: files.sources[1]: unknown key(s) ['enabld']`

**Meaning:** The YAML is not valid, or a key is unknown, missing or out of range. The message names the exact field.

**Likely causes:**
* Indentation or a typo
* A key from another provider or an older example
* A forbidden path (system secrets, SSH keys, the Docker socket, paths that are too broad)

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo backup-export validate-config
python3 -c 'import yaml;yaml.safe_load(open("/etc/backup-export/config.yaml"))'   # plain YAML syntax
```

**Safe fix:** Fix the named field; compare with the [schema](REF_CONFIG_SCHEMA.md).

**Success looks like:** `ok: server …` and the list of sources.

**Retry needed:** Yes. **Existing backup data affected:** None.

## Filesystem

### source_missing

**You see:** `<path> does not exist`

**Meaning:** A `files` source points at a path that is not there.

**Likely causes:**
* Typo
* The application moved
* A volume that is not mounted

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
ls -ld <path>
findmnt <path>
```

**Safe fix:** Correct `path`, or mount the volume.

**Success looks like:** `doctor` shows `path exists and is not a symbolic link`.

**Retry needed:** Yes. **Existing backup data affected:** None.

### unsafe_source

**You see:** `<path> is a symbolic link: configure the real path`

**Meaning:** The configured path is a symlink; following it could leave the approved area.

**Likely causes:**
* A symlinked application directory

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
readlink -f <path>
```

**Safe fix:** Configure the real path.

**Success looks like:** The source passes the doctor.

**Retry needed:** Yes. **Existing backup data affected:** None.

### unreadable_file

**You see:** `cannot read <file>: Permission denied`

**Meaning:** A file below the approved path is not readable by root (rare) or the path is on a restricted mount. The export fails instead of silently skipping it.

**Likely causes:**
* SELinux/AppArmor
* A FUSE mount that denies root
* A file that vanished during the archive

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo ls -l <file>
sudo journalctl -u backup-export-<source-id>.service | tail
```

**Safe fix:** Fix the permission or exclude the file with `excludes:`.

**Success looks like:** The run publishes.

**Retry needed:** Yes. **Existing backup data affected:** None.

## Docker

### container_not_running

**You see:** `no running container for <project>/<service>` or `container <name> is not running`

**Meaning:** The toolkit found no running container for the configured Compose project and service (or container name).

**Likely causes:**
* Wrong project or service name (the most common cause)
* The container is stopped or restarting
* The Compose project was renamed

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
docker compose ls
docker ps --format '{{.Names}}\t{{.Label "com.docker.compose.project"}}\t{{.Label "com.docker.compose.service"}}'
sudo backup-export preflight --source <source-id>
```

**Safe fix:** Copy the project and service from the label output into `project:` / `service:`. Start the container if it is stopped.

**Success looks like:** `doctor`: `container resolved and running`.

**Retry needed:** Yes, after fixing the names. **Existing backup data affected:** None.

### compose_project_not_found

**You see:** `no running container for <project>/<service>`

**Meaning:** Same as [`container_not_running`](#container_not_running) when the **project name** is wrong: the toolkit finds containers by Docker's own labels, never by reading your Compose file.

**Likely causes:**
* The project is named after its directory by default (`docker compose ls` shows the real one)
* `COMPOSE_PROJECT_NAME` or `-p` changed it

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
docker compose ls
docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' <container>
```

**Safe fix:** Use the project name exactly as shown by Docker.

**Success looks like:** `preflight` resolves the container.

**Retry needed:** Yes. **Existing backup data affected:** None.

### ambiguous_container

**You see:** `<project>/<service> runs 2 replicas: configure the container name of the one that holds the data`

**Meaning:** A scaled service has several containers; the toolkit refuses to guess which one holds the data.

**Likely causes:**
* `docker compose up --scale`

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
docker ps --filter label=com.docker.compose.service=<service>
```

**Safe fix:** Use `deployment: docker` with the exact `container:` name.

**Success looks like:** The source resolves to one container.

**Retry needed:** Yes. **Existing backup data affected:** None.

### docker_unavailable

**You see:** `docker ps failed: …`

**Meaning:** The Docker CLI or daemon did not answer.

**Likely causes:**
* Docker stopped
* The producer's PATH has no docker
* A permission problem on the socket (the producer runs as root)

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
systemctl status docker
sudo docker ps
```

**Safe fix:** Start Docker.

**Success looks like:** `docker ps` works.

**Retry needed:** Yes (it is retried by the next run). **Existing backup data affected:** None.

## Providers

### credential_missing

**You see:** `credential file <ref> does not exist`

**Meaning:** `credential_ref` names a file that is not in `/etc/backup-export/credentials/`.

**Likely causes:**
* Typo
* Not created yet

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo ls -l /etc/backup-export/credentials/
```

**Safe fix:** `sudo install -m 0600 /dev/null /etc/backup-export/credentials/<ref>` then `sudoedit` it; or remove `credential_ref` for trust authentication.

**Success looks like:** `doctor`: `credential file present and private`.

**Retry needed:** Yes. **Existing backup data affected:** None.

### credential_unsafe

**You see:** `credential <ref> must be owned by root and mode 0600 or stricter`

**Meaning:** The credential file is a symlink, group/world readable or not owned by root. The toolkit refuses to use it.

**Likely causes:**
* Created with the default umask
* Copied from elsewhere

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo ls -l /etc/backup-export/credentials/<ref>
```

**Safe fix:** `sudo chown root:root` and `sudo chmod 600` the file; never use a symlink.

**Success looks like:** The doctor passes.

**Retry needed:** Yes. **Existing backup data affected:** None.

### pg_auth_failed

**You see:** `PostgreSQL authentication failed` (journal: `password authentication failed`)

**Meaning:** PostgreSQL rejected the role or password.

**Likely causes:**
* Wrong or rotated password in the credential file
* Local socket trust vs TCP: with `host:` set, password authentication is used
* Wrong `username`

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo cat /etc/backup-export/credentials/<ref>   # only to compare; do not paste it anywhere
docker exec -it <container> psql -U <role> -d <db> -c 'select 1'
```

**Safe fix:** Put the right password in the file (no trailing text), or fix `username`.

**Success looks like:** The run reaches `[4/7]` pg_dump.

**Retry needed:** Yes. **Existing backup data affected:** None.

### pg_insufficient_permissions

**You see:** `the backup role lacks a required privilege`

**Meaning:** `pg_dump` was denied reading something.

**Likely causes:**
* The role lacks `pg_read_all_data` (PostgreSQL 14+)
* Row-level security hides rows

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
docker exec -it <container> psql -U postgres -c '\du <role>'
```

**Safe fix:** `GRANT pg_read_all_data TO <role>;` (never use a superuser).

**Success looks like:** pg_dump completes.

**Retry needed:** Yes. **Existing backup data affected:** None.

### pg_database_missing

**You see:** `a configured database does not exist`

**Meaning:** A name in `databases:` is not a database of this instance. The whole export fails (no half export).

**Likely causes:**
* Typo
* Database dropped or renamed

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
docker exec -it <container> psql -U <role> -d postgres -c '\l'
```

**Safe fix:** Correct `databases:`.

**Success looks like:** All databases dump.

**Retry needed:** Yes. **Existing backup data affected:** None.

### pg_unreachable

**You see:** `PostgreSQL did not accept the connection`

**Meaning:** The server is starting, stopping or the host/port is wrong.

**Likely causes:**
* PostgreSQL restarting
* Wrong `host`/`port`

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
docker logs --tail 50 <container>
docker exec <container> pg_isready
```

**Safe fix:** Wait for PostgreSQL, or correct host/port.

**Success looks like:** `pg_isready` accepts connections.

**Retry needed:** Yes. **Existing backup data affected:** None.

### pg_client_too_old

**You see:** `pg_dump in the container (…) is older than the server (…)`

**Meaning:** The toolkit refuses to create a dump with a client older than the server.

**Likely causes:**
* A sidecar image with an older client

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
docker exec <container> pg_dump --version
docker exec <container> psql -U <role> -tAc 'show server_version'
```

**Safe fix:** Use the PostgreSQL container itself (its client matches).

**Success looks like:** The versions match.

**Retry needed:** Yes. **Existing backup data affected:** None.

### pg_dump_failed

**You see:** `the PostgreSQL client failed: …`

**Meaning:** `pg_dump` or `pg_dumpall` exited with an error not covered by a specific code.

**Likely causes:**
* Disk full in the container
* A killed process

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo journalctl -u backup-export-<source-id>.service | tail -50
```

**Safe fix:** Read the quoted last line; fix and retry.

**Success looks like:** The run publishes.

**Retry needed:** Yes. **Existing backup data affected:** None.

### gitlab_backup_failed

**You see:** `gitlab-backup create failed: …`

**Meaning:** GitLab's own backup command failed. Nothing is published.

**Likely causes:**
* Not enough disk in the GitLab backup directory
* A GitLab maintenance task running
* The container was restarting

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
docker exec <container> df -h /var/opt/gitlab/backups
docker logs --tail 100 <container>
```

**Safe fix:** Free space, wait for GitLab to be healthy, rerun. Check `gitlab-backup` by hand only to read the error.

**Success looks like:** The run reaches `[5/7]`.

**Retry needed:** Yes. **Existing backup data affected:** None. A partial archive of this run stays in the container and is removed by a later run once it is a day old.

### config_capture_failed

**You see:** `could not archive the GitLab configuration files: …`

**Meaning:** A path in `config_files` does not exist inside the container.

**Likely causes:**
* A path from another GitLab layout

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
docker exec <container> ls -l /etc/gitlab
```

**Safe fix:** List only paths that exist (inside the container).

**Success looks like:** The run publishes `gitlab-config.tar`.

**Retry needed:** Yes. **Existing backup data affected:** None.

### artifact_copy_failed

**You see:** `could not copy the GitLab archive out of the container`

**Meaning:** The archive was created but copying it out failed.

**Likely causes:**
* Staging disk full
* A container restart

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
df -h /var/lib/backup-export
```

**Safe fix:** Free space; rerun.

**Success looks like:** Published.

**Retry needed:** Yes. **Existing backup data affected:** None.

### artifact_missing

**You see:** `gitlab-backup reported success but the archive for this execution does not exist`

**Meaning:** The archive is not where the toolkit looks.

**Likely causes:**
* `gitlab_rails['backup_path']` was changed from the default `/var/opt/gitlab/backups`

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
docker exec <container> gitlab-rails runner 'puts Gitlab.config.backup.path'
```

**Safe fix:** Set `backup_path:` for the source to that path (inside the container).

**Success looks like:** The archive is found.

**Retry needed:** Yes. **Existing backup data affected:** None.

### encryption_unavailable

**You see:** `encryption is enabled but the age binary is not installed`

**Meaning:** Encryption is on but `age` is missing. The toolkit fails closed: nothing is published unencrypted.

**Likely causes:**
* `age` not installed

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
command -v age
```

**Safe fix:** `sudo apt install age` or set `encryption.enabled: false` on purpose.

**Success looks like:** Published (encrypted).

**Retry needed:** Yes. **Existing backup data affected:** None.

### encryption_failed

**You see:** `age failed: …`

**Meaning:** The `age` command failed while encrypting an artifact. Nothing is published.

**Likely causes:**
* An invalid recipient
* A full disk

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
age --version
df -h /var/lib/backup-export
```

**Safe fix:** Fix the recipient list (`age1…` public keys only) or free space.

**Success looks like:** Published (encrypted).

**Retry needed:** Yes. **Existing backup data affected:** None: nothing was published.

## Integrity

### archive_invalid

**You see:** `the dump of <name> does not list correctly (pg_restore --list)` or `not a readable tar`

**Meaning:** The produced archive failed its structure check, so it was not published.

**Likely causes:**
* A truncated dump (disk full)
* A wrong database name in the archive header

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo journalctl -u backup-export-<source-id>.service | tail -30
df -h /var/lib/backup-export
```

**Safe fix:** Free space and rerun; if it repeats, keep the journal and open an issue.

**Success looks like:** Published.

**Retry needed:** Yes. **Existing backup data affected:** None: nothing was published.

### checksum_mismatch

**You see:** Backup Center: `SHA-256 mismatch after transfer` (code `checksum_mismatch`)

**Meaning:** The downloaded bytes do not match the checksum in the manifest, twice. Nothing is stored.

**Likely causes:**
* Corruption in transit or on the server
* A file changed on the server (see `export_changed`)

**Diagnose** (run on the BACKUP CENTER UI):

```bash [BACKUP CENTER UI]
sha256sum -c checksums.sha256   # in the export directory on the PRODUCTION SERVER
```

**Safe fix:** If the server's own copy verifies, retry the import; if not, the export is corrupt: the next export is a new one.

**Success looks like:** Import completes.

**Retry needed:** Yes (*Retry download*). **Existing backup data affected:** Nothing wrong was stored.

### export_changed

**You see:** Backup Center: `the published export changed`

**Meaning:** A published export must never change. A file's size or the manifest differs from what was first seen. Backup Center refuses it and never combines bytes of different versions.

**Likely causes:**
* Someone edited or replaced files in the exports directory
* Disk corruption

**Diagnose** (run on the BACKUP CENTER UI):

```bash [BACKUP CENTER UI]
ls -l --time-style=full-iso /var/lib/backup-export/sftp-root/exports/<provider>/<source>/<export-id>/
```

**Safe fix:** Investigate the server. The next export has a new id.

**Success looks like:** The next export imports.

**Retry needed:** No: that export is refused. **Existing backup data affected:** Nothing was imported.

## Storage

### low_disk

**You see:** `only 12% free (limit 20%)` or `N MiB free but the last export was M MiB`

**Meaning:** The run was refused **before** doing any work because the disk is too full for another export.

**Likely causes:**
* Several exports kept
* The GitLab backup directory shares the disk
* `min_free_disk_percent` too high for this disk

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
df -h /var/lib/backup-export
sudo du -sh /var/lib/backup-export/sftp-root/exports/*/* | sort -h | tail
docker exec <container> df -h /var/opt/gitlab/backups
```

**Safe fix:** Free space (lower `keep_last_successful` only if you accept fewer local copies), or move `/var/lib/backup-export` to a bigger disk. Do not delete exports by hand: let `backup-export retention` do it.

**Success looks like:** `preflight` passes.

**Retry needed:** Yes, after freeing space. **Existing backup data affected:** None.

### staging_full

**You see:** `private staging exceeds max_staging_bytes`

**Meaning:** Leftover staging directories fill the allowance.

**Likely causes:**
* Interrupted runs

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo du -sh /var/lib/backup-export/private-staging/*
```

**Safe fix:** Run `sudo backup-export retention` (it cleans stale staging directories) or raise `max_staging_bytes`.

**Success looks like:** A run starts.

**Retry needed:** Yes. **Existing backup data affected:** None.

### storage_pressure

**You see:** `protected exports alone exceed max_export_bytes`

**Meaning:** Exports protected by `minimum_age_hours`/`keep_last_successful` already exceed `max_export_bytes`. The toolkit defers generation instead of deleting protected exports.

**Likely causes:**
* `max_export_bytes` too small
* Exports grew

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo backup-export retention --dry-run
```

**Safe fix:** Raise `max_export_bytes`, add disk, or lower the retention guarantees consciously.

**Success looks like:** Generation resumes.

**Retry needed:** Yes. **Existing backup data affected:** Protected exports are untouched.

## Concurrency

### busy

**You see:** `another run holds <lock>` / `all backup slots are in use` (exit 75)

**Meaning:** Another run of the **same source** is active (the second run exits at once), or all `max_concurrent_backups` slots are in use (a run of another source waits up to 30 minutes for a slot).

**Likely causes:**
* A manual run during a scheduled one
* A very long GitLab backup

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
systemctl list-units 'backup-export-*' --state=running
ps aux | grep '[b]ackup-export run'
```

**Safe fix:** Wait for the running one. Raise `max_concurrent_backups` only if the server can take it.

**Success looks like:** The next run starts.

**Retry needed:** Yes (that is why the exit status is 75). **Existing backup data affected:** None.

### timeout

**You see:** `<command> exceeded <N>s`

**Meaning:** A provider command passed the run's deadline (`max_execution_minutes`).

**Likely causes:**
* A very large GitLab

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo journalctl -u backup-export-<source-id>.service | grep -E '\[[0-9]/7\]'
```

**Safe fix:** Raise `limits.max_execution_minutes` (the unit timeout follows after `render-systemd`).

**Success looks like:** Completes inside the new limit.

**Retry needed:** Yes. **Existing backup data affected:** None: nothing was published.

## Publication

### publish_cross_mount

**You see:** `OSError: [Errno 18] Invalid cross-device link` (toolkit 1.0.0) or `publish_cross_mount: staging and the export tree are on different mounts (EXDEV)`

**Meaning:** The atomic publication is a `rename` from private staging into the exports tree. systemd gives **each** `ReadWritePaths` entry its own bind mount, so with several entries the rename crosses a mount boundary and fails, **even on one disk**. The toolkit 1.0.0 units did this and the failure came at the end of a 3-minute GitLab backup.

**Likely causes:**
* An old generated unit with three `ReadWritePaths` entries
* Staging or exports on another filesystem or a separate mount
* Directories configured under different parents

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo backup-export doctor --source <source-id> --no-sshd   # tests inside the unit's sandbox
systemctl cat backup-export-<source-id>.service | grep ReadWritePaths
findmnt -T /var/lib/backup-export/private-staging; findmnt -T /var/lib/backup-export/sftp-root/exports
```

**Safe fix:** Upgrade to toolkit 1.0.1 or newer (1.1.0 also tests this at stage 2/7 and in `doctor`), then `sudo backup-export render-systemd && sudo systemctl daemon-reload`: the unit then has **one** writable path. If staging and exports really are on different filesystems, put `/var/lib/backup-export` on one filesystem: a copy would not be atomic and a partial export could be seen through SFTP, so the toolkit refuses it.

**Success looks like:** `doctor`: `one writable path in the unit` and `atomic publication inside the systemd sandbox` are PASS.

**Retry needed:** Yes, after the fix (1.1.0 and newer find this at stage 2/7, before any backup work). **Existing backup data affected:** Nothing was published; no export is partial. The archive stays in the GitLab container and is removed a day later by a later run.

### publish_cross_device

**You see:** `staging and exports are on different filesystems: atomic publication is impossible`

**Meaning:** Private staging and the exports tree are different filesystems.

**Likely causes:**
* Separate disks or volumes

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
findmnt -T /var/lib/backup-export/private-staging
findmnt -T /var/lib/backup-export/sftp-root/exports
```

**Safe fix:** Keep both under one dedicated directory on one filesystem.

**Success looks like:** `preflight` passes.

**Retry needed:** Yes. **Existing backup data affected:** None.

### publish_permission

**You see:** `cannot publish into <dir>: Permission denied` / `Read-only file system`

**Meaning:** The producer may not write where it must publish.

**Likely causes:**
* `ProtectSystem=strict` without the right `ReadWritePaths`
* A read-only mount
* Wrong ownership of `/var/lib/backup-export`

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo backup-export doctor
namei -l /var/lib/backup-export/sftp-root/exports
systemctl cat backup-export-<source-id>.service
```

**Safe fix:** Re-run `./install.sh` (idempotent) and `backup-export render-systemd`; remount read-write.

**Success looks like:** `preflight` passes.

**Retry needed:** Yes. **Existing backup data affected:** None.

### publish_exists

**You see:** `export <id> already exists: refusing to overwrite`

**Meaning:** An export with this id is already published. Exports are immutable and never overwritten.

**Likely causes:**
* Two runs raced on the same id (practically impossible)

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo backup-export list
```

**Safe fix:** Nothing: the existing export is untouched; rerun.

**Success looks like:** A new id is used.

**Retry needed:** Yes. **Existing backup data affected:** None.

### publish_probe_failed

**You see:** `publication test failed: …` / `private staging … is not usable`

**Meaning:** The publication probe could not run in this environment.

**Likely causes:**
* Staging directory not writable
* A full disk

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo backup-export doctor
```

**Safe fix:** Fix the named cause.

**Success looks like:** `preflight` passes.

**Retry needed:** Yes. **Existing backup data affected:** None.

## Internal

### internal

**You see:** `internal: <ExceptionType>: …`

**Meaning:** An unexpected error. The journal has the traceback.

**Likely causes:**
* A bug or an unexpected environment

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo journalctl -u backup-export-<source-id>.service | tail -80
```

**Safe fix:** Keep the journal lines and open an issue; the next run is independent.

**Success looks like:** n/a

**Retry needed:** Usually yes. **Existing backup data affected:** Nothing partial is published.

## Installation

### privileged_account

**You see:** `[FAIL] no privileged group membership` / `no interactive shell` / `no sudo access`

**Meaning:** The `backup-export` account has more rights than the design allows.

**Likely causes:**
* Someone added it to `docker`, `sudo` or `adm`
* A real shell was set

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
id backup-export
getent passwd backup-export
sudo -l -U backup-export
```

**Safe fix:** `sudo gpasswd -d backup-export <group>`; `sudo usermod --shell /usr/sbin/nologin backup-export`; remove sudoers entries.

**Success looks like:** `doctor`: Installation all PASS.

**Retry needed:** n/a **Existing backup data affected:** None.

## systemd

### timer_unit_missing

**You see:** `Failed to enable unit: Unit file backup-export-<name>.timer does not exist`

**Meaning:** The unit name you typed is not one of the generated ones. Units are always named after the **configured source ids**.

**Likely causes:**
* A source id from another example (for instance `gitlab-main` while the file says `gitlab-prod`)
* `render-systemd` was not run, or the source is disabled

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
sudo backup-export schedule
ls /etc/systemd/system/backup-export-*
sudo backup-export validate-config
```

**Safe fix:** Run `sudo backup-export render-systemd`: it prints the exact `enable --now` command for your ids. Copy that.

**Success looks like:** `systemctl list-timers 'backup-export-*'` shows your timers.

**Retry needed:** Yes. **Existing backup data affected:** None.

### service_failed

**You see:** `backup-export-<source-id>.service: Failed with result 'exit-code'`

**Meaning:** A scheduled or manual unit run failed. The reason is the error code in the journal.

**Likely causes:**
* Any code in this page

**Diagnose** (run on the PRODUCTION SERVER):

```bash [PRODUCTION SERVER]
systemctl status backup-export-<source-id>.service
sudo journalctl -u backup-export-<source-id>.service -n 80 --no-pager
```

**Safe fix:** Find the line `… failed: <code>: …` and open the matching section.

**Success looks like:** The unit's last result is `success`.

**Retry needed:** Depends on the code. **Existing backup data affected:** A failed run publishes nothing.

## SSH

### key_rejected

**You see:** Backup Center: `the server rejected the export key` (the host key matched)

**Meaning:** SFTP authentication failed for the dedicated account.

**Likely causes:**
* The key in `/etc/ssh/authorized_keys/backup-export` is not this server's key
* `from=` does not match the address the server sees (Docker or NAT)
* `AllowUsers` excludes the account
* sshd was not reloaded

**Diagnose** (run on the BACKUP CENTER UI):

```bash [BACKUP CENTER UI]
sudo ssh-keygen -lf /etc/ssh/authorized_keys/backup-export   # compare with the key fingerprint on the server page
sudo journalctl -u ssh -n 40 --no-pager
sudo sshd -T -C user=backup-export,host=x,addr=<BC address> | grep -Ei 'authorizedkeysfile|allowusers|forcecommand'
```

**Safe fix:** Install the right key with `./install.sh --pubkey-file <key> --from-ip <the address the log shows>`. Test by temporarily removing the `from="…",` part.

**Success looks like:** BACKUP CENTER UI: Test SFTP passes.

**Retry needed:** Yes. **Existing backup data affected:** None.

## SSH security

### hostkey_mismatch

**You see:** Backup Center: `SSH host key verification failed` / `host key mismatch`

**Meaning:** The server presented a key other than the one you approved. Backup Center never retries this and never trusts it automatically.

**Likely causes:**
* The server was reinstalled
* Someone is impersonating the server

**Diagnose** (run on the BACKUP CENTER UI):

```bash [BACKUP CENTER UI]
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub   # on the PRODUCTION SERVER
```

**Safe fix:** If **you** changed the server, compare that fingerprint and approve it with *replace*. Otherwise investigate before doing anything.

**Success looks like:** Test SFTP passes with the verified fingerprint.

**Retry needed:** Only after you verified the change. **Existing backup data affected:** Nothing was imported.

## Networking

### sftp_unreachable

**You see:** Backup Center: `production server unreachable over SFTP` / `Connection timed out`

**Meaning:** Backup Center could not connect. This says nothing about whether the server is generating backups: it is shown as *unknown*, never as failed.

**Likely causes:**
* Firewall or port
* The server is down
* The `from=` pin

**Diagnose** (run on the BACKUP CENTER SERVER):

```bash [BACKUP CENTER SERVER]
nc -vz {{prod_host}} {{ssh_port}}   # from the BACKUP CENTER SERVER
sudo systemctl status ssh   # on the PRODUCTION SERVER
```

**Safe fix:** Open the port for Backup Center's address; check the pin.

**Success looks like:** Test SFTP passes.

**Retry needed:** Yes (it retries by itself). **Existing backup data affected:** None.

## Discovery

### no_exports_discovered

**You see:** Backup Center: `Nothing published yet` / discovery lists no export

**Meaning:** The server has not published a completed export for this source.

**Likely causes:**
* No run happened yet
* The source is disabled or failing
* `server_id` in the toolkit config differs from the registered one (manifests are rejected)

**Diagnose** (run on the BACKUP CENTER UI):

```bash [BACKUP CENTER UI]
sudo backup-export list
sudo backup-export schedule
sudo cat /var/lib/backup-export/sftp-root/exports/status/health.json
```

**Safe fix:** Run `sudo backup-export run --source <source-id>`; then *Discover exports*.

**Success looks like:** The export appears as *Waiting for import*.

**Retry needed:** Yes. **Existing backup data affected:** None.

## Import

### import_lagging

**You see:** Backup Center: `Import lagging` / alert `export_import_failed`

**Meaning:** Completed exports are waiting but are not being imported. Production is not affected.

**Likely causes:**
* Backup Center storage full
* The worker is down
* Repeated download failures

**Diagnose** (run on the BACKUP CENTER SERVER):

```bash [BACKUP CENTER SERVER]
docker compose ps   # on the BACKUP CENTER SERVER
docker compose logs worker | tail
```

**Safe fix:** Fix the cause shown on the export row; imports continue oldest first.

**Success looks like:** `Up to date`.

**Retry needed:** Yes. **Existing backup data affected:** Exports stay on the server until its local retention removes them (see [expired](#remote_artifact_expired)).

### remote_artifact_expired

**You see:** Backup Center: `the export was removed by the production server's local retention before it was imported`

**Meaning:** The server deleted it (older than `minimum_age_hours` and beyond `keep_last_successful`) before Backup Center imported it. Backup Center never asks for a new one.

**Likely causes:**
* A long Backup Center outage
* Local retention too short

**Diagnose** (run on the BACKUP CENTER UI):

```bash [BACKUP CENTER UI]
sudo backup-export retention --dry-run
```

**Safe fix:** Raise `keep_last_successful` / `minimum_age_hours`, or import more often. The server keeps producing new exports.

**Success looks like:** Newer exports import.

**Retry needed:** No for this export. **Existing backup data affected:** The newest exports are intact.

### manifest_invalid

**You see:** Backup Center: export shown as **Rejected** (`manifest_invalid`, `manifest_schema`, `manifest_mismatch`, `manifest_too_large`)

**Meaning:** The manifest is untrusted input and failed validation (schema, ids, names, sizes, a different `server_id` or `source_id`). A rejected manifest is never trusted again.

**Likely causes:**
* `server_id` in the toolkit config differs from the registered server
* A producer bug
* A hostile or corrupted file

**Diagnose** (run on the BACKUP CENTER UI):

```bash [BACKUP CENTER UI]
sudo python3 -m json.tool /var/lib/backup-export/sftp-root/exports/<provider>/<source>/<export-id>/manifest.json | head -30
```

**Safe fix:** Fix the cause on the server (most often `server_id`); the next export is a new id.

**Success looks like:** The next export imports.

**Retry needed:** No for the rejected export. **Existing backup data affected:** Nothing was imported.

### too_many_attempts

**You see:** Backup Center: `too_many_attempts`

**Meaning:** The import failed five times.

**Likely causes:**
* A persistent download problem

**Diagnose** (run on the BACKUP CENTER UI):

```bash [BACKUP CENTER UI]
See the error on the export row.
```

**Safe fix:** Fix the cause, then *Retry download*.

**Success looks like:** Imported.

**Retry needed:** Yes. **Existing backup data affected:** None.

## Recovery

### gitlab_version_mismatch

**You see:** `GitLab version mismatch` during a restore, or the rehearsal host refuses the archive

**Meaning:** GitLab restores only into the **same version and edition** that made the backup.

**Likely causes:**
* Restoring into a different tag or CE vs EE
* An upgrade happened after the backup

**Diagnose** (run on the ADMIN WORKSTATION):

```bash [ADMIN WORKSTATION]
python3 -m json.tool manifest.json | grep -E 'gitlab_version|edition'   # on the host that has the export
docker exec <container> cat /opt/gitlab/embedded/service/gitlab-rails/VERSION
```

**Safe fix:** Start the rehearsal container with the exact version and edition from the manifest, restore, then upgrade through GitLab's supported path.

**Success looks like:** `gitlab-backup restore` finishes.

**Retry needed:** Yes, with the right image. **Existing backup data affected:** None.

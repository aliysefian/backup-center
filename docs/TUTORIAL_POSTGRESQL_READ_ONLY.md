<!-- provider: postgresql -->
# Tutorial: back up PostgreSQL (Docker Compose) with Read-only Backup Export

From two Ubuntu servers to verified, scheduled PostgreSQL logical backups. The production server runs `pg_dump` itself; Backup Center only downloads the finished dumps.
This guide covers a PostgreSQL running as a Compose service (`deployment: docker-compose`) and, in [step 6](#step-6-configure-the-postgresql-source), a standalone container (`deployment: docker`).
For GitLab use the [GitLab tutorial](TUTORIAL_GITLAB_READ_ONLY.md): GitLab needs no PostgreSQL role and no database credentials.

Values such as `{{server_id}}`, `{{source_id}}` and `{{compose_service}}` come from the **Interactive setup guide**; fill them in there once.

| Machine | What runs there |
|---|---|
| **PRODUCTION SERVER** (`{{prod_host}}`) | PostgreSQL in Docker, the backup-export toolkit, the restricted SFTP account, systemd timers |
| **BACKUP CENTER SERVER** (`{{bc_ip}}`) | Backup Center and its storage |
| **BACKUP CENTER UI** | Registering, approving, discovering, importing, verifying |
| **ADMIN WORKSTATION** | Building the toolkit package (optional) |
| **INSIDE CONTAINER** | `pg_dump` (run by the toolkit), `psql` for the one-time role setup |

## Step 1. Identify the PostgreSQL deployment

**Where:** PRODUCTION SERVER.

```bash [PRODUCTION SERVER]
docker compose ls
docker ps --format '{{.Names}}\t{{.Label "com.docker.compose.project"}}\t{{.Label "com.docker.compose.service"}}\t{{.Image}}'
```

```text output
{{container}}	{{compose_project}}	{{compose_service}}	postgres:16
```

You need the Compose **project** (`{{compose_project}}`) and **service** (`{{compose_service}}`). A standalone container (not started by Compose) has no labels: you then use its **container name** and `deployment: docker`.

## Step 2. Create a dedicated backup role (once)

**Where:** INSIDE CONTAINER (through `docker exec`). Never use a superuser for backups.

```bash [INSIDE CONTAINER]
docker exec -it {{container}} psql -U postgres -c "CREATE ROLE {{pg_role}} LOGIN PASSWORD 'a-long-random-password';"
docker exec -it {{container}} psql -U postgres -c "GRANT pg_read_all_data TO {{pg_role}};"   # PostgreSQL 14 or newer
```

Put that password in a **root-only file on the production server** (step 6), never in `config.yaml`. If PostgreSQL trusts local socket connections you may omit the password and `credential_ref`.

## Step 3. Register the server (BACKUP CENTER UI)

Read-only Export → **Register a server**: Server id `{{server_id}}`, Host `{{prod_host}}`, SSH port `{{ssh_port}}`, Export account `backup-export`, **Pin the key to** `{{bc_ip}}`. Copy the displayed **public key** to the production server:

```bash [PRODUCTION SERVER]
sudo tee /tmp/backup-center.pub >/dev/null <<'KEY'
ssh-ed25519 AAAA...paste-the-public-key-here... backup-center:{{server_id}}
KEY
```

The private key stays in Backup Center. The *client key* you copied identifies Backup Center to the server; the *host key* (step 10) identifies the server to Backup Center.

## Step 4. Get and verify the toolkit

```bash [ADMIN WORKSTATION]
git clone https://github.com/aliysefian/backup-center && cd backup-center
git checkout export-v{{toolkit_version}}
bash tools/backup-export/release.sh dist
scp dist/backup-export-{{toolkit_version}}.tar.gz dist/backup-export-{{toolkit_version}}.tar.gz.sha256 you@{{prod_host}}:/tmp/
```

Or download both files from the *Releases* page once `export-v{{toolkit_version}}` is published.

```bash [PRODUCTION SERVER]
cd /tmp
sha256sum -c backup-export-{{toolkit_version}}.tar.gz.sha256
tar xzf backup-export-{{toolkit_version}}.tar.gz && cd backup-export-{{toolkit_version}}
```

## Step 5. Install the toolkit

```bash [PRODUCTION SERVER]
sudo ./install.sh --pubkey-file /tmp/backup-center.pub --from-ip {{bc_ip}}
id backup-export && getent passwd backup-export && groups backup-export
sudo backup-export doctor --no-sshd
```

The installer creates the `backup-export` account itself (no password, `/usr/sbin/nologin`, no sudo, no Docker group, own group only). Do not create it by hand. It starts nothing and schedules nothing; PostgreSQL is neither stopped nor reconfigured.

## Step 6. Configure the PostgreSQL source

**Where:** PRODUCTION SERVER, file `/etc/backup-export/config.yaml` (root, 0600).

```bash [PRODUCTION SERVER]
sudo install -m 0600 /dev/null /etc/backup-export/credentials/{{source_id}}
sudoedit /etc/backup-export/credentials/{{source_id}}    # the password of {{pg_role}}, nothing else
```

```yaml [PRODUCTION SERVER: /etc/backup-export/config.yaml]
version: 1
server_id: {{server_id}}

postgresql:
  instances:
    - id: {{source_id}}
      enabled: true
      deployment: docker-compose           # standalone container: deployment: docker and container: {{container}}
      project: {{compose_project}}
      service: {{compose_service}}
      username: {{pg_role}}
      databases: [{{pg_databases}}]        # explicit: nothing is added automatically
      globals_backup: true                 # roles (no password hashes) with pg_dumpall --globals-only
      credential_ref: {{source_id}}        # file /etc/backup-export/credentials/{{source_id}}
      schedule: {on_calendar: "*-*-* 00/6:00:00", expected_interval_hours: 6}

retention: {minimum_age_hours: 72, keep_last_successful: 3}
limits: {max_concurrent_backups: 1, min_free_disk_percent: 20, max_execution_minutes: 180}
```

How it works: for every listed database the toolkit runs `docker exec … pg_dump --format=custom` **inside the container** (so the client always matches the server), validates it with `pg_restore --list`, then `pg_dumpall --globals-only --no-role-passwords` once. The password reaches the container only as an environment variable name (`docker exec -e PGPASSWORD`), never in an argument list. A new database is **never** included automatically: add it to `databases` on purpose. If any listed database fails, **nothing is published**.

```bash [PRODUCTION SERVER]
sudo backup-export validate-config
sudo backup-export preflight --source {{source_id}}
```

## Step 7. Run the first backup

```bash [PRODUCTION SERVER]
sudo backup-export run --source {{source_id}}
sudo backup-export list
```

```text output
INFO [1/7] Validating source configuration ({{source_id}}, postgresql_logical, enabled) (elapsed 0s)
INFO [2/7] Checking disk space and publication compatibility (elapsed 0s)
INFO [3/7] Resolving the PostgreSQL container ({{compose_project}}/{{compose_service}}) (elapsed 0s)
INFO [4/7] Running pg_dump for 1 database(s) (elapsed 0s)
INFO pg_dump {{source_id}}/{{pg_databases}}.dump
INFO [5/7] Collecting roles and recovery metadata (elapsed 8s)
INFO [6/7] Generating manifest and checksums (elapsed 9s)
INFO [7/7] Publishing the completed export (elapsed 9s)
INFO Export 20261221T010000Z-3fa9c2d1 published for {{source_id}}: 2411520 bytes in 2 artifact(s), 9s total. Backup generation AND publication are complete; Backup Center has not imported it yet
```

Logical dumps restore each database as of the start of its own dump: there is **no point-in-time recovery**, and separate databases are **not consistent with each other**.

**If it fails:** [`pg_auth_failed`](TROUBLESHOOTING_EXPORT.md#pg_auth_failed), [`pg_insufficient_permissions`](TROUBLESHOOTING_EXPORT.md#pg_insufficient_permissions), [`pg_database_missing`](TROUBLESHOOTING_EXPORT.md#pg_database_missing), [`container_not_running`](TROUBLESHOOTING_EXPORT.md#container_not_running), [`credential_unsafe`](TROUBLESHOOTING_EXPORT.md#credential_unsafe).

## Step 8. Schedule it

```bash [PRODUCTION SERVER]
sudo backup-export render-systemd
```

It prints the exact commands for your source ids; they are:

```bash [PRODUCTION SERVER]
sudo systemctl daemon-reload
sudo systemctl enable --now {{unit_timer}} backup-export-retention.timer backup-export-status.timer
systemctl list-timers 'backup-export-*'
sudo systemctl start --no-block {{unit_service}}
sudo journalctl -u {{unit_service}} -f
sudo backup-export doctor
```

Units are always `backup-export-<source-id>.service|.timer` for the ids in your configuration. See [systemd units](REF_SYSTEMD.md). Enabling a timer schedules the next run; it does not run one now.

## Step 9. Connect Backup Center and import (BACKUP CENTER UI)

1. On the production server: `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`; type that `SHA256:…` in **Approve the host key**.
2. **Test SFTP**, **Discover exports**, tick `{{source_id}}`, **Create import sources**, **Import now**.
3. Open the snapshot: checksum and structure (`pg_restore --list`) are verified automatically.

## Step 10. Verify recoverability

On the snapshot page run the **restore verification**: each dump is restored into the isolated `restore-db` service (databases only; roles are not part of it). Only the class `RESTORE_VERIFIED` means *proven restorable*. Manual procedure and what is not covered: [verify and restore](RO_VERIFY_RESTORE.md).

## Step 11. Production acceptance checklist

- [ ] `id backup-export`: own group only, `/usr/sbin/nologin`; `doctor` has no `[FAIL]`.
- [ ] `validate-config` shows `{{source_id}}` enabled; every database you need is listed.
- [ ] A role with `pg_read_all_data` (not a superuser), credential file mode 0600 owned by root.
- [ ] Timers listed by `systemctl list-timers 'backup-export-*'`; a manual run and a systemd run both published.
- [ ] Host key approved by a fingerprint you read on the server.
- [ ] Imported and verified; a restore verification passed.
- [ ] Disk room for staging + dumps + `keep_last_successful` exports ([calculator](OPS_STORAGE_RETENTION.md)).
- [ ] Alerts for *no new export* and *import lagging* are on ([monitoring](OPS_MONITORING.md)).

# Tutorial: protect a production server with Read-only Backup Export

Follow this from an unprotected server to a verified, scheduled backup that Backup Center can only **download**. The website also has an
**interactive version** of this tutorial (*Interactive setup guide* in the left menu): you type your values once and every command and the
configuration file update. Reference: [Read-only Backup Export](READ_ONLY_EXPORT.md).

The example: a server `prod1` (203.0.113.50) running a Docker Compose project `shop` with a PostgreSQL service `db` (database `shop`), and
Backup Center at 203.0.113.10. Replace the values with yours.

```mermaid
flowchart TD
  A[1. Register the server in Backup Center] --> B[2. Verify and download the toolkit]
  B --> C[3. Install it on the server]
  C --> D[4. Describe what to back up]
  D --> E[5. Make the first export by hand]
  E --> F[6. Schedule it and run the doctor]
  F --> G[7. Approve the host key]
  G --> H[8. Test, discover, import]
  H --> I[9. Rehearse a restore]
  I --> J[10. Migrate off standard SSH]
```

## Before you start
* You are an **administrator** in Backup Center and can use `sudo` on the production server.
* On the server: Ubuntu or Debian, OpenSSH server, `python3` (3.10+) and `python3-yaml`, and Docker for PostgreSQL or GitLab.
* A PostgreSQL role for backups, not a superuser:
  ```sql
  CREATE ROLE backup_user LOGIN PASSWORD 'a-long-random-password';
  GRANT pg_read_all_data TO backup_user;   -- PostgreSQL 14+
  ```
* Backup Center needs `sftp` and `ssh-keygen` (already in the standard image). You do **not** give Backup Center any administrator access to the server.

## Step 1. Register the server (Backup Center)
**Read-only Export → Register a server.** Server id `prod1`, name, host `203.0.113.50`, account `backup-export`, and *pin the key to* `203.0.113.10`.
You get a **public key** and its fingerprint. A key pair is generated for this server only; the private key stays in Backup Center and is never shown. Save the public key on the server as `/tmp/backup-center.pub`.

## Step 2. Get and verify the toolkit (server)
Get the toolkit. **Option A, always available:** build it on a trusted machine from a checkout of this repository, copy it to the server, and verify the copy:
```bash
git clone https://github.com/aliysefian/backup-center && cd backup-center
git checkout <the commit or tag you reviewed>
bash tools/backup-export/release.sh dist          # writes dist/backup-export-1.0.1.tar.gz and .sha256
scp dist/backup-export-1.0.1.tar.gz* you@server:/tmp/
```
The build is reproducible: building it twice, or on two machines, gives the same checksum, so you can compare. **Option B:** once a release `export-v1.0.1` has been published (the `release-export` workflow does this when a tag is pushed), download the `.tar.gz` and `.sha256` from the repository's *Releases* page.

Then, on the server:
```bash
sha256sum -c backup-export-1.0.1.tar.gz.sha256      # must print: OK
tar xzf backup-export-1.0.1.tar.gz && cd backup-export-1.0.1
```
Compare the checksum with the one published next to the release on GitHub. There is no `curl | bash` step.

## Step 3. Install it (server)
```bash
sudo ./install.sh --pubkey-file /tmp/backup-center.pub --from-ip 203.0.113.10
```
This creates the shell-less `backup-export` account, locked-down directories, the toolkit and the restricted OpenSSH configuration; validates `sshd -t` first and reloads only if valid; then prints diagnostics. It **schedules nothing** and touches no container.
If it says *sshd rejected the configuration*, it already restored the previous state and did not reload: read the message above it.

## Step 4. Describe what to back up (server)
Save as `/etc/backup-export/config.yaml` (root, mode 0600); the wizard and the interactive guide generate it for you:
```yaml
version: 1
server_id: prod1
postgresql:
  instances:
    - id: shop-db
      deployment: docker-compose
      project: shop
      service: db
      username: backup_user
      databases: ["shop"]          # explicit: nothing is added automatically
      globals_backup: true
      credential_ref: shop-db
      schedule: {on_calendar: "*-*-* 00/6:00:00", expected_interval_hours: 6}
retention: {minimum_age_hours: 72, keep_last_successful: 3}
```
Put the password in a root-only file, never in the configuration:
```bash
sudo install -m 0600 /dev/null /etc/backup-export/credentials/shop-db
sudoedit /etc/backup-export/credentials/shop-db      # the password of backup_user, nothing else
sudo backup-export validate-config                    # ok: server prod1, 1 PostgreSQL, ...
```

## Step 5. Make the first export by hand (server)
```bash
sudo backup-export run --source shop-db
sudo backup-export list
```
The application stays online. You should see an export id such as `20261219T010000Z-3fa9c2d1`.
If it fails: `pg_auth_failed` (wrong password), `pg_insufficient_permissions` (grant `pg_read_all_data`), `container_not_running` (check the Compose project and service).

## Step 6. Schedule it and prove the controls (server)
```bash
sudo backup-export render-systemd && sudo systemctl daemon-reload
sudo systemctl enable --now backup-export-shop-db.timer backup-export-retention.timer backup-export-status.timer
sudo backup-export doctor
```
Every line must be `[PASS]`. A successful SFTP login proves none of the security controls: the doctor checks them on the host.

## Step 7. Approve the host key
On the server: `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`. In the wizard, type the `SHA256:…` fingerprint you read. Backup Center trusts the server only for exactly that key. If it says *nothing was trusted*, the server presented a different key: stop and find out why.

## Step 8. Test, discover, import (Backup Center)
In the wizard: **Test SFTP**, **Discover exports**, tick `shop-db` → **Create import sources**, then **Import now**. Open the snapshot: the checksum and the structure (`pg_restore --list`) were verified automatically, and the snapshot is dated when the server finished the export.

## Step 9. Rehearse a restore
On the snapshot page run **restore verification**. It restores each database into the isolated restore database. Only `RESTORE_VERIFIED` means *proven restorable* (databases only, not roles). Do this before you rely on the backup.

## Step 10. Migrate off standard SSH
If this host had a standard SSH source, open the server page → **Migration**. The checklist is computed where Backup Center can know (toolkit seen, first export imported, verified, old schedules disabled) and asks for your statement where it cannot (restore rehearsed, migration approved, **old SSH access revoked on the server**). It stays *not security-complete* until you revoke the old access yourself. See [section 14](READ_ONLY_EXPORT.md#14-migrating-from-standard-ssh).

Use a **new id** for the read-only registration if the old one is taken (for example `prod1-ro`): the old way keeps working under its own id until you disable it (*Disable the old way* in the migration checklist). When you no longer need a registration: **Retire** keeps every imported backup; **Delete** removes the registration and frees the id, but is refused while a job runs or backups exist.

## What to check every day
The three chips of each source say three different things: **SFTP** (what Backup Center observed), **exports on schedule / no new export / server reports a failure** (what the production server did) and **up to date / import lagging** (what was imported). A server Backup Center cannot reach is shown as *unknown*, never as failed.

## If something goes wrong
* Suspected Backup Center compromise: on the server `sudo rm /etc/ssh/authorized_keys/backup-export`. Nothing else needs to change.
* Remove everything: `sudo ./uninstall.sh` (keeps your exports and configuration).
* More: [troubleshooting table](READ_ONLY_EXPORT.md#15-troubleshooting).

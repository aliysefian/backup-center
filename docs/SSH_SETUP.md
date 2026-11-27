# SSH setup for production servers

Backup Center connects to each production server over SSH with a key, runs a fixed set of commands, and pulls files with rsync. This page shows how to create a least-privilege account, what restrictions are possible, and how to establish host-key trust safely.

## 1. What the account is used for

All remote commands are built from validated configuration, quoted with `shlex`, and executed through the user's login shell (`ssh user@host '<script>'`). The set of things executed on the production host:

| Purpose | Programs |
| --- | --- |
| Connectivity, discovery | `true`, `command -v <tool>`, `test -d/-r/-x/-w` |
| Per-job staging dir | `rm -rf`, `mkdir -p -m 700` below `remote_tmp_dir` (`bc-<job-id>`, removal is restricted to paths of that form) |
| Database dump (host mode) | `psql`, `pg_dump`, `pg_dumpall`, wrapped in `nice` and, if present, `ionice` |
| Database dump (docker mode) | `docker exec -i -e PGPASSWORD <container> pg_dump / pg_dumpall / psql` |
| Hashing and sizes | `xargs -0 -r sha256sum`, `xargs -0 -r stat -c '%s %n'` |
| File transfer | `rsync` (server side, read-only for directories; `--delete` is only ever applied to the local mirror) |
| Optional hooks | your absolute-path `freeze`/`unfreeze`/`snapshot` commands ([BACKUP_CONFIGURATION.md](BACKUP_CONFIGURATION.md#3-consistency-modes-and-hooks)) |

Requirements on the production host:

* GNU coreutils and findutils (`sha256sum`, `stat -c`, `xargs -0 -r`, `nice`) and `rsync`. BusyBox/BSD variants are not supported.
* A POSIX shell as the user's login shell (bash or dash). `nologin` or `rbash` will not work because the commands are executed via the shell.
* For `mode: host`: `psql`, `pg_dump`, `pg_dumpall` on the user's `PATH`. For `mode: docker`: `docker` and permission to use it. For `mode: tunnel`: SSH TCP forwarding to the database port.
* Passphrase-protected private keys are not supported (`ssh-keygen -y` must succeed without a passphrase, and `BatchMode=yes` is used).

## 2. Create the account

Debian/Ubuntu (adapt for other distributions):

```bash
sudo useradd --create-home --shell /bin/bash backup-reader
sudo usermod -p '*' backup-reader          # no password, but not "locked": key login still allowed
sudo install -d -m 700 -o backup-reader -g backup-reader /home/backup-reader/.ssh
```

Use `usermod -p '*'`, not `passwd -l`: with `UsePAM yes` a locked (`!`) account may be refused even for key authentication.

The user must be able to read what you back up and nothing more. Prefer groups or ACLs over broad permissions:

```bash
sudo setfacl -R  -m u:backup-reader:rX /var/www/application/media
sudo setfacl -R -d -m u:backup-reader:rX /var/www/application/media     # new files
sudo setfacl -R  -m u:backup-reader:rX /var/backups/application
```

Every directory on the path needs the execute bit for the user (`namei -l /var/www/application/media`). Any unreadable file inside a synced directory makes `rsync` exit 23 and fails the job; fix permissions or add an `excludes` pattern.

Do not give the account `sudo`. The product has no `sudo rsync` mode; if files are not readable by an ordinary user, fix the permissions instead.

Create a scratch directory for dumps if you do not want `/var/tmp`:

```bash
sudo install -d -m 700 -o backup-reader -g backup-reader /var/backups/bc-tmp
# then in the source: ssh.remote_tmp_dir: /var/backups/bc-tmp   (absolute, only [A-Za-z0-9_./-])
```

## 3. Create the key on the backup server

```bash
cd /path/to/backup-center
ssh-keygen -t ed25519 -N '' -C 'backup-center@backup-host' -f secrets/sources/production_ssh_key
chmod 600 secrets/sources/production_ssh_key
```

`-N ''` is required (no passphrase). The private key must be readable by `BC_UID` (the default is your uid). It is mounted read-only into the worker at `/run/secrets/sources/production_ssh_key`. If you add the source through the UI instead, paste the private key into the form; it is stored as a `0600` file under `BACKUP_ROOT/data/secrets/<source-id>/ssh_key` (see [SECURITY.md](SECURITY.md#3-secret-handling)).

## 4. Install the public key with restrictions

On the production server, append one line to `/home/backup-reader/.ssh/authorized_keys` (mode 600, directory 700, both owned by `backup-reader`):

```
from="203.0.113.10",no-port-forwarding,no-agent-forwarding,no-X11-forwarding,no-pty ssh-ed25519 AAAAC3...  backup-center@backup-host
```

| Option | Why |
| --- | --- |
| `from="..."` | accept the key only from the backup server's address (comma-separated list or CIDR allowed) |
| `no-port-forwarding` | not needed for `host` and `docker` modes |
| `no-agent-forwarding`, `no-X11-forwarding` | never used |
| `no-pty` | no commands need a terminal |

On OpenSSH 7.2 or newer, `restrict` disables all of these at once and is a safer default for future options. It is also compatible with the above because only plain command execution is needed:

```
from="203.0.113.10",restrict ssh-ed25519 AAAAC3...
```

**Tunnel mode** needs port forwarding to the database only. Replace `no-port-forwarding` with an explicit allow-list:

```
from="203.0.113.10",restrict,port-forwarding,permitopen="127.0.0.1:5432" ssh-ed25519 AAAAC3...
```

(`permitopen` must match the `postgresql.host` and `port` of the source as the production host sees them.)

Server-side defence in depth, in `sshd_config`:

```
Match User backup-reader
    PasswordAuthentication no
    AllowTcpForwarding no        # use "local" and keep permitopen for tunnel mode
    X11Forwarding no
    AllowAgentForwarding no
    PermitTTY no
```

and allow inbound TCP/22 only from the backup server at the firewall.

### Why there is no forced command

A `command="..."` forced command would be the strongest restriction, but the product needs several different programs (`sh -c` scripts, `rsync --server`, `sha256sum`, `stat`, `pg_dump`, `docker exec`, user hooks) through the same key. A single forced command cannot serve them, and a wrapper that filters the original command would have to re-implement the product's command set. So the restriction available today is: unprivileged user, read-only filesystem permissions, source address, no forwarding, no pty, and monitoring. Treat the private key as a credential that can read everything the user can read and run any command that user can run.

## 5. Host-key trust (`known_hosts`)

Backup Center always runs ssh with `StrictHostKeyChecking=yes`, `UserKnownHostsFile=<known_hosts_path of the source>`, `GlobalKnownHostsFile=/dev/null` and `BatchMode=yes`. Setting `strict_host_key_checking: false` is rejected by validation. A changed or unknown key fails the job with error code `ssh_hostkey` and is never retried.

### Verify the fingerprint out of band

1. On the production server (console or a channel you already trust):

   ```bash
   ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
   # 256 SHA256:AbC...  root@prod (ED25519)
   ```

2. From the backup server:

   ```bash
   ssh-keyscan -t ed25519 -p 22 production.example.com > /tmp/hostkey
   ssh-keygen -lf /tmp/hostkey            # compare with step 1
   ```

3. Only if they match, install it:

   ```bash
   install -m 600 /tmp/hostkey secrets/sources/known_hosts
   ```

Format: `host key-type base64` for port 22; `[host]:2222 key-type base64` for other ports. The host string must be exactly the `ssh.host` you configure (name or IP, not both). Hashed entries (`ssh-keygen -H`) work too.

### The UI flow

In the source wizard, step "Server Connection", an admin presses "Discover host key". The API container runs `ssh-keyscan` against `host:port` and shows each offered key with its fingerprint. Nothing is trusted automatically: each key has an "I verified this fingerprint out-of-band" checkbox that must be ticked before the key can be adopted; the adopted lines are stored as `data/secrets/<source-id>/known_hosts`. Compare the displayed SHA256 fingerprint with step 1 above. Note that discovery runs from the `api` container's network position, which is a different path than the worker's.

### Key rotation on the server

After a legitimate host-key change (reinstall, key rotation), jobs fail with `ssh_hostkey` until you replace the `known_hosts` file after repeating the verification. Do not "fix" it by deleting the file's contents without verifying.

## 6. Test the connection

```bash
docker compose exec worker backup-center preflight --source production-01
```

Expected checks: `ssh private key`, `known_hosts`, `ssh authentication + host key`, `remote tool: rsync/sha256sum/xargs/nice` (plus `pg_dump`, `psql`, `pg_dumpall` for host mode or `docker` for docker mode), PostgreSQL server and each database, each directory, `remote temp dir writable`.

Raw SSH test with the exact options Backup Center uses:

```bash
docker compose exec worker ssh -o BatchMode=yes -o StrictHostKeyChecking=yes \
  -o UserKnownHostsFile=/run/secrets/sources/known_hosts -o GlobalKnownHostsFile=/dev/null \
  -o IdentitiesOnly=yes -i /run/secrets/sources/production_ssh_key backup-reader@production.example.com 'id; command -v rsync sha256sum'
```

In the UI, Sources, "Test connection" enqueues a short `connection_test` job and stores the health result on the source.

## 7. Rotating the SSH key

1. Generate a new key pair (section 3, new file name).
2. Add the new public key as a second line in `authorized_keys`.
3. Point the source at it: replace the file in `secrets/sources/` and update `private_key_path`, or upload the new private key in the source form (the stored key is overwritten).
4. Run `backup-center preflight --source <id>`, then one backup.
5. Remove the old key line from `authorized_keys`, and delete the old private key file.

## 8. Troubleshooting pointers

| Symptom | See |
| --- | --- |
| `Host key verification failed` / `ssh_hostkey` | [TROUBLESHOOTING.md](TROUBLESHOOTING.md#ssh-host-key-verification-failed-ssh_hostkey) |
| `Permission denied (publickey)` / `ssh_auth` | [TROUBLESHOOTING.md](TROUBLESHOOTING.md#permission-denied-publickey-ssh_auth) |
| rsync exit 23 | [TROUBLESHOOTING.md](TROUBLESHOOTING.md#rsync-exit-codes) |

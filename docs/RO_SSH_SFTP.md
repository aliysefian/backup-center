# Configure SSH and SFTP

The installer does all of this; this page explains it, so you can review it and test it.

## Two different keys

| Key | Belongs to | Where it lives | What it proves |
|---|---|---|---|
| **Client key** (`ssh-ed25519 …`) | Backup Center, one per registered server | Private half in Backup Center (never shown); public half in `/etc/ssh/authorized_keys/backup-export` on the production server | Backup Center is allowed to log in as `backup-export` |
| **Host key** (`/etc/ssh/ssh_host_ed25519_key.pub`) | The production server | On the production server; its fingerprint approved in Backup Center | This is really the server |

Backup Center never trusts a host key it was not told to trust: you read the fingerprint **on the server** (`ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`) and type it into the wizard.

## What is installed

`/etc/ssh/sshd_config.d/50-backup-export.conf`, affecting only `Match User backup-export`:

```text
AuthenticationMethods publickey
PasswordAuthentication no
KbdInteractiveAuthentication no
AuthorizedKeysFile /etc/ssh/authorized_keys/%u
ChrootDirectory /var/lib/backup-export/sftp-root
ForceCommand internal-sftp -R -d /exports
PermitTTY no   PermitTunnel no   PermitUserRC no
AllowAgentForwarding no   AllowTcpForwarding no   X11Forwarding no   DisableForwarding yes
MaxSessions 4
```

and the key line `restrict,from="{{bc_ip}}" ssh-ed25519 …` in the root-owned authorized-keys file. Two independent layers keep the tree read-only: the SFTP server's `-R`, and the filesystem (root-owned, no write permission for the account).

## Test it yourself

```bash [PRODUCTION SERVER]
sudo sshd -t && sudo sshd -T -C user=backup-export,host=x,addr={{bc_ip}} | grep -Ei 'forcecommand|chrootdirectory|passwordauthentication|disableforwarding'
sudo backup-export doctor
```

From Backup Center's address, only SFTP works: `ssh backup-export@{{prod_host}} id` is refused; `put`, `rm`, `rename`, `mkdir` and `chmod` fail; nothing outside `/exports` is visible. The test suite runs these attempts against a real `sshd`; see [security controls](REF_SECURITY_CONTROLS.md).

## Rotate and revoke

* **Rotate:** register the replacement key in Backup Center, run `sudo ./install.sh --pubkey-file <new key> --from-ip {{bc_ip}}` (it replaces the authorized key), test, done.
* **Emergency revocation:** `sudo rm /etc/ssh/authorized_keys/backup-export` (new logins stop at once), `sudo pkill -u backup-export` (ends open sessions). Nothing else on the server needs to change.
* **Host key changed** (reinstalled server): verify the new fingerprint on the server, then approve it with *replace* in the wizard.

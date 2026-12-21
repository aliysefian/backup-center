# Security incident response

## Backup Center may be compromised (or its key leaked)

What the attacker can do with the export key: **download published exports**, and nothing else (no commands, Docker, uploads, deletions). The production server needs no repair; cut the access first.

```bash [PRODUCTION SERVER]
sudo rm /etc/ssh/authorized_keys/backup-export       # new SFTP logins stop at once
sudo pkill -u backup-export                          # ends open sessions
sudo journalctl -u ssh --since '7 days ago' | grep backup-export    # what connected, from where, when
```

Then:

1. **Treat every downloadable export as read by the attacker.** That includes database contents, and `gitlab-secrets.json` and TLS keys if you included them (`include_secrets`, `config_files`) or role password hashes (`globals_role_passwords`). Rotate what those protect on your own schedule (application credentials, GitLab secrets as GitLab documents, TLS certificates).
2. Verify nothing was altered: exports are root-owned with no write permission for the account, and `sha256sum -c checksums.sha256` in an export directory confirms its contents.
3. Rebuild Backup Center from a clean host. Register the server again: a **new key pair** is generated; install it with `./install.sh --pubkey-file <new key>` (it replaces the old one). Approve the host key again by fingerprint.
4. Central copies (Backup Center storage, S3) are **not** protected by read-only SFTP: check them; use immutable or offsite repositories ([offsite storage](OFFSITE_STORAGE.md)).

## The production server may be compromised

Out of the toolkit's threat model: the producer runs as root with Docker access. Exports generated after the compromise cannot be trusted. Restore from the newest export that **predates** it, into a clean environment, and rotate credentials.

## A leaked Standard SSH key (legacy)

Revoke it in that account's `authorized_keys` on the server immediately. This is exactly what [migrating](RO_MIGRATE.md) removes.

## Afterwards

Keep the journal lines and the SFTP auth log, record the timeline, and review [security controls](REF_SECURITY_CONTROLS.md).

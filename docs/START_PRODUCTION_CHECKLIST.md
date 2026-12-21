# Production deployment checklist

Print it, tick it, keep it with your change record.

## Before
- [ ] You chose the architecture on purpose ([choose](START_CHOOSE_ARCHITECTURE.md)).
- [ ] The two servers and their addresses are written down, including the address the production server sees Backup Center connect from.
- [ ] You know the real Compose project and service (Docker labels), not guesses.
- [ ] Disk is planned ([calculator](OPS_STORAGE_RETENTION.md)).
- [ ] Any existing backup job of the application is known (overlapping native GitLab backups compete for disk and CPU).

## Production server
- [ ] The toolkit package was verified (`sha256sum -c`) before it ran as root.
- [ ] `id backup-export` shows its own group only and `/usr/sbin/nologin`; it was created by the installer.
- [ ] `/etc/backup-export/config.yaml`: every source you want has `enabled: true`; `validate-config` agrees.
- [ ] Credentials (PostgreSQL) live in `/etc/backup-export/credentials/`, mode 0600, root.
- [ ] `backup-export preflight` has no FAIL, including *atomic publication inside the systemd sandbox*.
- [ ] A manual run and a systemd run both published an export.
- [ ] Timers are enabled: `systemctl list-timers 'backup-export-*'`.
- [ ] `backup-export doctor` has no FAIL.

## Backup Center
- [ ] The host key was approved from a fingerprint read **on the server**.
- [ ] SFTP test passes; exports discovered; import sources created; the first import completed.
- [ ] Verification shows checksum and structure; a **restore rehearsal** succeeded.
- [ ] An S3 repository is assigned if you need an offsite copy.
- [ ] Alerts are on for: no new export, import lagging, server reports a failure, host key mismatch.

## Security
- [ ] Nothing in the setup gave Backup Center a shell, Docker or sudo on the server.
- [ ] If migrating: the old schedule is off and the old key was revoked **on the server**.
- [ ] You decided on purpose about `include_secrets`, encryption and what is *not* in the backup.

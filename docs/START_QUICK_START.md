# Quick start

Two servers, about thirty minutes, for a PostgreSQL or GitLab server. Details and explanations are in the provider tutorials; this page is the shortest correct path.

1. **BACKUP CENTER UI** → *Read-only Export* → *Register a server*. Copy the public key it shows to `/tmp/backup-center.pub` on the production server.
2. **ADMIN WORKSTATION** → build and copy the toolkit: `bash tools/backup-export/release.sh dist` (see [install the toolkit](RO_INSTALL_TOOLKIT.md)), then on the **PRODUCTION SERVER** `sha256sum -c` and unpack it.
3. **PRODUCTION SERVER** → `sudo ./install.sh --pubkey-file /tmp/backup-center.pub --from-ip <Backup Center address>`.
4. **PRODUCTION SERVER** → edit `/etc/backup-export/config.yaml` (the wizard proposes one; every source `enabled: true`), then `sudo backup-export validate-config` and `sudo backup-export preflight`.
5. **PRODUCTION SERVER** → `sudo backup-export run --source <source-id>`.
6. **PRODUCTION SERVER** → `sudo backup-export render-systemd` and copy the commands it prints; then `sudo backup-export doctor`.
7. **BACKUP CENTER UI** → approve the host key (fingerprint read on the server), *Test SFTP*, *Discover exports*, *Create import sources*, *Import now*.
8. Verify and rehearse a restore ([verify and restore](RO_VERIFY_RESTORE.md)).

The **interactive setup guide** in the left menu generates every command and the configuration file from your values. Pick your provider: [GitLab](TUTORIAL_GITLAB_READ_ONLY.md) or [PostgreSQL](TUTORIAL_POSTGRESQL_READ_ONLY.md).

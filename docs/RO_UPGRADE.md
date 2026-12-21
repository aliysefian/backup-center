# Upgrade

## The toolkit on a production server

**Where:** PRODUCTION SERVER.

```bash [ADMIN WORKSTATION]
git checkout export-v<new-version> && bash tools/backup-export/release.sh dist
scp dist/backup-export-<new-version>.tar.gz* you@{{prod_host}}:/tmp/
```

```bash [PRODUCTION SERVER]
cd /tmp && sha256sum -c backup-export-<new-version>.tar.gz.sha256 && tar xzf backup-export-<new-version>.tar.gz && cd backup-export-<new-version>
sudo ./install.sh --pubkey-file /tmp/backup-center.pub --from-ip {{bc_ip}}   # idempotent: keeps config.yaml, credentials and every export
sudo backup-export --version
sudo backup-export render-systemd && sudo systemctl daemon-reload            # regenerate units (the new version may change them)
sudo backup-export doctor
```

Existing exports, state, configuration and credentials are never touched. A run in progress finishes with the old code; the next start uses the new one.

### What changed in 1.1.0

* `backup-export preflight` and a **grouped doctor** (PASS / WARN / FAIL / SKIP) that also tests atomic publication inside the unit's own systemd sandbox, and flags a unit with several writable paths.
* Every run starts with a preflight (stage 2/7) and logs `[n/7]` stages; stable error codes with links to the [troubleshooting center](TROUBLESHOOTING_EXPORT.md).
* `enabled: false` is now supported on **file** sources too; `render-systemd` prints the exact commands for your source ids; `backup-export schedule` lists units.
* GitLab: the archive in the container is removed only **after** a successful publication (stale ones older than a day are cleaned), TLS/SSH keys in `config_files` mark the configuration archive sensitive, and `backup_path` is configurable.
* Existing configurations, credentials, exports and units keep working unchanged.

### Upgrading from 1.0.0

Version 1.0.0 generated units with several `ReadWritePaths` entries. Each was its own mount inside the service, so the final atomic rename failed with `OSError: [Errno 18] Invalid cross-device link` after the backup had been built. **1.0.1** generates one writable parent; **1.1.0** adds the preflight that finds this in the first second and a `doctor` check that flags an old unit. After installing 1.0.1 you **must** run `render-systemd` and `daemon-reload`. Quick fix without the package: in each `backup-export-*.service` set `ReadWritePaths=/var/lib/backup-export` (one path) and run `systemctl daemon-reload`.

## Backup Center

Standard procedure: back up the metadata, deploy, check ([Upgrade notes](UPGRADE_NOTES.md)). Migrations are additive; rollback means restoring the pre-upgrade metadata database and the previous image (disable `export_import` sources first: an older image rejects them).

## Rollback of the toolkit

Unpack the previous release and run its `install.sh`, then `render-systemd` and `daemon-reload`.

## Uninstall

`sudo ./uninstall.sh` (keeps exports and configuration). See [install the toolkit](RO_INSTALL_TOOLKIT.md).

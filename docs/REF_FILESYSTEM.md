# Reference: filesystem layout and permissions

On the **PRODUCTION SERVER**. The installer creates and checks all of this; `backup-export doctor` re-verifies it.

```text
/etc/backup-export/                      root 0700   config.yaml (0600), config.example.yaml, credentials/ (0700)
/usr/local/libexec/backup-export/        root 0755   the toolkit (not writable by anyone else)
/usr/local/sbin/backup-export            symlink to the toolkit entry point
/etc/ssh/authorized_keys/backup-export   root 0644   restrict[,from="ADDR"] ssh-ed25519 ...
/etc/ssh/sshd_config.d/50-backup-export.conf          the Match User block
/etc/systemd/system/backup-export-*      root        generated units
/var/lib/backup-export/                  root 0755   ONE parent for the three trees below (one mount inside the units)
├── private-staging/                     root 0700   exports are built here; never reachable through SFTP
├── state/                               root 0700   locks, last-run state
└── sftp-root/                           root:backup-export 0750   the ChrootDirectory
    └── exports/                         root:backup-export 0750
        ├── postgresql/<source>/<export-id>/   {<db>.dump, globals.sql, manifest.json, checksums.sha256}
        ├── gitlab/<source>/<export-id>/       {gitlab-backup.tar, gitlab-config.tar, manifest.json, checksums.sha256}
        ├── files/<source>/<export-id>/        {<source>.tar.gz, manifest.json, checksums.sha256}
        └── status/                            inventory.json, schedules.json, health.json
```

* The export tree is readable by **root and the `backup-export` group only** (directories 0750, files 0640). No other local user, service or container can read dumps or secrets.
* OpenSSH requires every component of the chroot path to be root-owned and not group/other **writable**.
* An export id is `YYYYMMDDTHHMMSSZ-<8 hex>`. A directory without `manifest.json`, or starting with a dot, is not an export.
* Inside the GitLab container the native archive is written to `backup_path` as `<export-id>_gitlab_backup.tar`. It is removed after a **successful publication**; after a failed one it stays and is removed by a later run once it is a day old. Archives GitLab itself makes (different names) are never touched.

Where the bytes are at each stage: [storage and retention](OPS_STORAGE_RETENTION.md).

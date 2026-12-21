<!-- provider: postgresql -->
# Several applications on one server

One toolkit, one configuration, any number of sources. Each source has its own `id`, schedule and optional retention; the id names its export folder, its two systemd units and its import source in Backup Center, so ids must be unique across providers.

```yaml [PRODUCTION SERVER: /etc/backup-export/config.yaml]
version: 1
server_id: {{server_id}}

postgresql:
  instances:
    - {id: shop-db,  enabled: true, deployment: docker-compose, project: shop,  service: db, username: backup_user, databases: [shop], credential_ref: shop-db, globals_backup: true}
    - {id: tasks-db, enabled: true, deployment: docker-compose, project: tasks, service: db, username: backup_user, databases: [tasks], credential_ref: tasks-db}

gitlab:
  instances:
    - {id: gitlab-prod, enabled: true, deployment: docker-compose, project: gitlab, service: gitlab, config_files: [/etc/gitlab/gitlab.rb]}

files:
  sources:
    - {id: shop-media,   enabled: true, path: /opt/shop/media}
    - {id: shop-compose, enabled: true, path: /opt/shop/compose.yml}     # the Compose file of the application, as its own source

limits: {max_concurrent_backups: 1, min_free_disk_percent: 20, max_execution_minutes: 360}
```

Things that matter with several sources:

* **Concurrency.** `max_concurrent_backups: 1` runs one source at a time on this server; the others wait up to 30 minutes for a slot. Give timers different `on_calendar` times so they do not queue (`RandomizedDelaySec` helps a little).
* **Units.** `render-systemd` generates `backup-export-shop-db.timer`, `backup-export-tasks-db.timer`, `backup-export-gitlab-prod.timer`, `backup-export-shop-media.timer` and `backup-export-shop-compose.timer`; `sudo backup-export schedule` lists them. A disabled source gets none.
* **Two Compose projects, one server.** Each source names its own `project` and `service`; the toolkit finds containers by Docker labels, never by parsing a Compose file.
* **Companion sources.** A GitLab export does not contain your Compose file, `.env` or Runner configuration; back those up as `files` sources. Never point a `files` source at a live database volume: use the PostgreSQL provider.
* **In Backup Center** each export source becomes its own import source (`<server-id>-<source-id>`), with its own retention, S3 assignment and verification. A [Backup Group](INFRASTRUCTURE_AND_POSTGRESQL.md) can track them together as one application (it does not make them transactionally consistent).
* **Disk.** Sum the sources in the [calculator](OPS_STORAGE_RETENTION.md): `keep_last_successful` applies per source.

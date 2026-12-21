<!-- provider: postgresql -->
# Standalone PostgreSQL container

A PostgreSQL container started with plain `docker run` (not Docker Compose) has no Compose labels. Use `deployment: docker` and the **container name**.

```bash [PRODUCTION SERVER]
docker ps --format 'table {{.Names}}\t{{.Image}}\t{{.Status}}'
```

```yaml [PRODUCTION SERVER: /etc/backup-export/config.yaml]
version: 1
server_id: {{server_id}}
postgresql:
  instances:
    - id: {{source_id}}
      enabled: true
      deployment: docker
      container: {{container}}              # the exact name from docker ps; renaming the container breaks the source
      username: {{pg_role}}
      databases: [{{pg_databases}}]
      globals_backup: true
      credential_ref: {{source_id}}
```

Everything else is identical to the [PostgreSQL tutorial](TUTORIAL_POSTGRESQL_READ_ONLY.md): create the role (`GRANT pg_read_all_data`), the credential file (root, 0600), `validate-config`, `preflight`, first run, `render-systemd`, then import in Backup Center. The dump runs **inside** the container (`docker exec … pg_dump --format=custom`), so the client matches the server, and the container is not stopped or reconfigured.

If the container is recreated under a different name, update `container:`; `preflight` and `doctor` show `container_not_running` until you do ([troubleshooting](TROUBLESHOOTING_EXPORT.md#container_not_running)).

# Error codes

> Generated from `bexport/errors.py`. The code is what appears in the journal, in `backup-export` output, and (as a sanitized category) in the status the server publishes to Backup Center. Each links to its section of the [troubleshooting center](TROUBLESHOOTING_EXPORT.md).

| Code | Area | Meaning | Retry without changing anything |
|---|---|---|---|
| [`disabled`](TROUBLESHOOTING_EXPORT.md#disabled) | configuration | the source is switched off in the local configuration (enabled: false) | no: fix the cause first |
| [`unknown_source`](TROUBLESHOOTING_EXPORT.md#unknown_source) | configuration | the source id is not in the configuration | no: fix the cause first |
| [`config_invalid`](TROUBLESHOOTING_EXPORT.md#config_invalid) | configuration | the configuration file is not valid | no: fix the cause first |
| [`source_missing`](TROUBLESHOOTING_EXPORT.md#source_missing) | filesystem | the configured path does not exist | no: fix the cause first |
| [`unsafe_source`](TROUBLESHOOTING_EXPORT.md#unsafe_source) | filesystem | the configured path is a symbolic link or otherwise unsafe | no: fix the cause first |
| [`unreadable_file`](TROUBLESHOOTING_EXPORT.md#unreadable_file) | filesystem | a file inside the approved path cannot be read | no: fix the cause first |
| [`container_not_running`](TROUBLESHOOTING_EXPORT.md#container_not_running) | docker | no running container for the configured Compose project/service or container name | no: fix the cause first |
| [`ambiguous_container`](TROUBLESHOOTING_EXPORT.md#ambiguous_container) | docker | the Compose service runs several replicas | no: fix the cause first |
| [`docker_unavailable`](TROUBLESHOOTING_EXPORT.md#docker_unavailable) | docker | the Docker CLI failed | yes |
| [`credential_missing`](TROUBLESHOOTING_EXPORT.md#credential_missing) | providers | the credential file named by credential_ref does not exist | no: fix the cause first |
| [`credential_unsafe`](TROUBLESHOOTING_EXPORT.md#credential_unsafe) | providers | the credential file is a symlink, group/world readable or not owned by root | no: fix the cause first |
| [`pg_auth_failed`](TROUBLESHOOTING_EXPORT.md#pg_auth_failed) | providers | PostgreSQL rejected the password | no: fix the cause first |
| [`pg_insufficient_permissions`](TROUBLESHOOTING_EXPORT.md#pg_insufficient_permissions) | providers | the backup role lacks a privilege | no: fix the cause first |
| [`pg_database_missing`](TROUBLESHOOTING_EXPORT.md#pg_database_missing) | providers | a configured database does not exist | no: fix the cause first |
| [`pg_unreachable`](TROUBLESHOOTING_EXPORT.md#pg_unreachable) | providers | PostgreSQL did not accept the connection | yes |
| [`pg_client_too_old`](TROUBLESHOOTING_EXPORT.md#pg_client_too_old) | providers | pg_dump in the container is older than the server | no: fix the cause first |
| [`pg_dump_failed`](TROUBLESHOOTING_EXPORT.md#pg_dump_failed) | providers | pg_dump failed | yes |
| [`gitlab_backup_failed`](TROUBLESHOOTING_EXPORT.md#gitlab_backup_failed) | providers | gitlab-backup create failed | yes |
| [`config_capture_failed`](TROUBLESHOOTING_EXPORT.md#config_capture_failed) | providers | the GitLab configuration files could not be archived | no: fix the cause first |
| [`artifact_copy_failed`](TROUBLESHOOTING_EXPORT.md#artifact_copy_failed) | providers | the archive could not be copied out of the container | yes |
| [`artifact_missing`](TROUBLESHOOTING_EXPORT.md#artifact_missing) | providers | an expected artifact does not exist or is empty | yes |
| [`archive_invalid`](TROUBLESHOOTING_EXPORT.md#archive_invalid) | integrity | an archive failed its structure check | yes |
| [`encryption_unavailable`](TROUBLESHOOTING_EXPORT.md#encryption_unavailable) | providers | encryption is enabled but `age` is not installed | no: fix the cause first |
| [`encryption_failed`](TROUBLESHOOTING_EXPORT.md#encryption_failed) | providers | age failed | yes |
| [`low_disk`](TROUBLESHOOTING_EXPORT.md#low_disk) | storage | not enough free disk space for the export | no: fix the cause first |
| [`staging_full`](TROUBLESHOOTING_EXPORT.md#staging_full) | storage | private staging exceeds max_staging_bytes | no: fix the cause first |
| [`storage_pressure`](TROUBLESHOOTING_EXPORT.md#storage_pressure) | storage | protected exports alone exceed max_export_bytes | no: fix the cause first |
| [`busy`](TROUBLESHOOTING_EXPORT.md#busy) | concurrency | another run of this source (or all backup slots) is active | yes |
| [`timeout`](TROUBLESHOOTING_EXPORT.md#timeout) | concurrency | a command exceeded the execution deadline | yes |
| [`publish_cross_mount`](TROUBLESHOOTING_EXPORT.md#publish_cross_mount) | publication | staging and the export tree are on different mounts (EXDEV) | no: fix the cause first |
| [`publish_cross_device`](TROUBLESHOOTING_EXPORT.md#publish_cross_device) | publication | staging and the export tree are on different filesystems | no: fix the cause first |
| [`publish_permission`](TROUBLESHOOTING_EXPORT.md#publish_permission) | publication | the producer may not write where it must publish | no: fix the cause first |
| [`publish_exists`](TROUBLESHOOTING_EXPORT.md#publish_exists) | publication | an export with this id already exists | no: fix the cause first |
| [`publish_probe_failed`](TROUBLESHOOTING_EXPORT.md#publish_probe_failed) | publication | the publication test failed in this environment | no: fix the cause first |
| [`internal`](TROUBLESHOOTING_EXPORT.md#internal) | internal | an unexpected error; the log has the traceback | no: fix the cause first |

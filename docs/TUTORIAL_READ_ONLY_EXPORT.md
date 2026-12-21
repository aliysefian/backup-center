# Read-only Backup Export: start here

The server makes its own backups; Backup Center only downloads the finished ones, read-only. Pick the guide for what you back up. Each is a complete, ordered walkthrough from two Ubuntu servers to a verified, scheduled, imported backup, with every command labelled with where it runs (**PRODUCTION SERVER**, **BACKUP CENTER SERVER**, **BACKUP CENTER UI**, **ADMIN WORKSTATION**, **INSIDE CONTAINER**).

| You back up | Guide |
|---|---|
| **GitLab** in Docker Compose | [GitLab tutorial](TUTORIAL_GITLAB_READ_ONLY.md) |
| **PostgreSQL** in Docker Compose | [PostgreSQL tutorial](TUTORIAL_POSTGRESQL_READ_ONLY.md) |
| A standalone PostgreSQL container | [Standalone PostgreSQL](PROVIDER_STANDALONE_POSTGRESQL.md) |
| Several applications on one server | [Multiple applications](PROVIDER_MULTIPLE_APPS.md) |

Prefer to be guided? Open the **Interactive setup guide** in the left menu: choose the provider, describe the two servers, and it generates every command and the configuration file from one set of values.

Task pages: [install the toolkit](RO_INSTALL_TOOLKIT.md) · [configure sources](RO_CONFIGURE_SOURCES.md) · [SSH and SFTP](RO_SSH_SFTP.md) · [scheduling](RO_SCHEDULING.md) · [import](RO_IMPORT.md) · [verify and restore](RO_VERIFY_RESTORE.md) · [upgrade](RO_UPGRADE.md) · [migrate from Standard SSH](RO_MIGRATE.md).

Not sure it is the right mode? [Choose your backup architecture](START_CHOOSE_ARCHITECTURE.md). Something failed? [Troubleshooting center](TROUBLESHOOTING_EXPORT.md).

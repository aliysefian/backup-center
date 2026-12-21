# Choose your backup architecture

| | Standard SSH | Read-only Backup Export |
|---|---|---|
| Who generates the backup | Backup Center, by running commands on the server | The server, from its own systemd timers |
| Channel | `ssh user@host <command>` and rsync | SFTP only (`internal-sftp -R`, chrooted) |
| If Backup Center is fully compromised | The attacker has whatever the SSH account can do on every server | The attacker can **download published exports** and nothing else |
| Database credentials | Stored in Backup Center (write-only) | Only on the server (`/etc/backup-export/credentials`, root) |
| Backup Center offline | Nothing is backed up | The server keeps backing up; Backup Center imports what it missed |
| Schedule, scope, retention | Decided centrally | Decided on the server |
| Docker discovery and coverage map | Yes | No (only what the server publishes about itself) |
| Needs software on the server | No | Yes: the toolkit (Python, systemd, OpenSSH) |
| Providers | files, PostgreSQL, GitLab, Compose configuration | files, PostgreSQL, GitLab |

**Choose Read-only Backup Export when** the server holds production data you cannot afford to lose control of, the server must not give any central system a shell, or you want backups to continue while Backup Center is down.

**Choose Standard SSH when** you cannot install software on the server, you want Backup Center to discover Docker infrastructure, or the provider you need is not in the export toolkit.

You can run both: existing Standard SSH sources keep working, and [migrating](RO_MIGRATE.md) a server is a deliberate, reversible procedure.

```mermaid
flowchart TD
  Q1{"Can you install a small tool on the production server?"}
  Q1 -- no --> SSH["Standard SSH"]
  Q1 -- yes --> Q2{"Must a compromised Backup Center be unable to run commands there?"}
  Q2 -- yes --> RO["Read-only Backup Export"]
  Q2 -- no --> Q3{"Need Docker discovery and the coverage map?"}
  Q3 -- yes --> SSH
  Q3 -- no --> RO
```

Then pick your provider: [GitLab](TUTORIAL_GITLAB_READ_ONLY.md), [PostgreSQL in Compose](TUTORIAL_POSTGRESQL_READ_ONLY.md), [standalone PostgreSQL](PROVIDER_STANDALONE_POSTGRESQL.md), [several applications on one server](PROVIDER_MULTIPLE_APPS.md).

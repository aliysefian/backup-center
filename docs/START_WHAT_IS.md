# What is Backup Center?

Backup Center is a self-hosted backup and recovery platform. It stores backups centrally, verifies them at several levels, replicates them to S3-compatible storage, and keeps recovery understandable under pressure.

It can obtain backups in two ways:

* **Standard SSH**: Backup Center connects to the production server and runs the backup commands there. Simple, but the key Backup Center holds is a command channel to every server.
* **Read-only Backup Export**: the production server makes its own backups with a small local toolkit and publishes only finished ones; Backup Center downloads them over read-only SFTP. A compromised Backup Center cannot run commands on, or change anything on, the production server. This is the recommended mode for security-sensitive servers.

What Backup Center gives you in both modes: one catalog of backups, signed manifests, integrity checks, restore verification, retention, offsite copies, alerts, and a recovery workflow.

Where to go next: [Choose your backup architecture](START_CHOOSE_ARCHITECTURE.md), [requirements](START_REQUIREMENTS.md), [quick start](START_QUICK_START.md).

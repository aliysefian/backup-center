# Reference: implementation limitations

Stated so that nothing is assumed.

**Tested here:** the toolkit against real PostgreSQL 16 containers (several databases, hostile names, an empty database, password authentication over TCP, concurrent writes); the installer, doctor, uninstaller and the SSH restrictions against a **real sshd** (OpenSSH 9.6, Ubuntu 24.04 container); the generated units under **real systemd** in a privileged container (including the reproduced `EXDEV` failure and the preflight that prevents it); Backup Center importing through the real `sftp` binary with a killed transfer resumed by `reget`; a Level-4 restore of an imported PostgreSQL export.

**Not tested:**

* A **real GitLab**. The GitLab path was exercised against a stand-in container with a `gitlab-backup` script that writes an archive the way GitLab does. `gitlab-backup create` on a real, large GitLab (duration, disk, behaviour of components) was not run.
* A **GitLab restore** from an imported export: it is a manual rehearsal, never automated.
* Real `age` encryption (a stand-in script was used).
* Two separate Ubuntu virtual machines: the production side and Backup Center were exercised in containers on one host.
* Other OpenSSH, Debian or Ubuntu versions; very large exports; CPU and memory limits for Docker workloads.

**By design:** no PITR or WAL archiving, no physical backups, no automatic production restore, no MySQL/MariaDB/MongoDB; no Docker discovery in this mode (only what the server publishes); logical dumps are consistent per database, not across databases; a files export is a live copy and not application-consistent; the toolkit never deletes files you did not let it create; Backup Center never deletes or changes anything remote.

**Known gaps:** GitLab's native archive does not contain `gitlab.rb`, `gitlab-secrets.json`, TLS keys, Compose files or Runner configuration (the toolkit collects some only when configured); data in external object storage is not covered; progress inside `gitlab-backup create` cannot be shown (the toolkit shows stages and elapsed time, never invented percentages).

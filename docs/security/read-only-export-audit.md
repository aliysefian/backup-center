# Read-only Backup Export: codebase audit (Phase 0)

Audited on branch `feature/read-only-backup-export`, created from `main` at the merge of PR #4. Everything below was read in the
code; nothing is assumed from the documentation.

## 1. What exists and what is reused

| Area | Finding | Decision |
|---|---|---|
| Remote server model | `infra_servers` (migration 0009) only *references* a connection source (`connection_source_id`); a "server" has no credentials of its own. SSH settings live in each `Source.config["ssh"]` (`SSHConfig`: host, port, username, `private_key_path`, `known_hosts_path`, `connect_timeout`, `remote_tmp_dir`). | Reuse. A read-only export server is an `InfraServer` whose connection source has `ssh.mode = "read_only_export"`. |
| SSH implementation | `providers/ssh/client.py`: `SSHClient.exec/exec_shell` run `ssh user@host <cmd>`; `rsh_command()` feeds rsync; `ssh_base_opts()` is always `StrictHostKeyChecking=yes`, `UserKnownHostsFile=<per source>`, `BatchMode`, `IdentitiesOnly`. **Every remote operation, including rsync, needs a remote shell.** | Reuse the option builder. Add a hard guard: in `read_only_export` mode `exec_shell` and `rsh_command` raise `ReadOnlyModeError`, so no code path can run a command. |
| SFTP / SCP | None. Nothing in the repository speaks SFTP. | New `providers/export/sftp.py`, a thin wrapper over the OpenSSH `sftp` binary in batch mode (same binary family, same known_hosts options, no new Python dependency). |
| Credential storage | Keys and known_hosts are 0600 files under `data/secrets/<source>/` (`services/sources.py: write_secret`). **They are not encrypted at rest**, contrary to the prompt's assumption. The application cannot generate keys; the user pastes one. | Reuse the storage as is and document it honestly. Add Ed25519 key generation (`ssh-keygen`) so a per-server key pair can be created in the UI. |
| Host key verification | `scan_host_key()` (ssh-keyscan + fingerprint) and an admin-confirmed `known_hosts`; `ssh_failure_kind` classifies `hostkey` as a security failure that is never retried. | Reuse unchanged; mismatch maps to a dedicated notification. |
| Provider registry | `providers/application/registry.py`: keys `gitlab`, `postgresql_logical`, `compose_config`. | Add `export_import` (the central side of an export). |
| PostgreSQL / GitLab providers | They generate **remotely over SSH** (`detached.py`, `RemotePostgres`). That is exactly the channel this feature removes. | Not reused on the central side. The production-side toolkit re-implements the same logic locally with the same safety rules (quoted conninfo, per-database dumps, `pg_restore --list`, no passwords in argv) and the same artifact conventions. |
| Docker discovery | Remote `docker` commands over SSH. | Cannot run in export mode. Coverage is driven by the toolkit's **published inventory**, labelled as such. |
| Execution engine | `application/runner.py` + `stages.py`: nine durable stages, per-artifact transfer checkpoints, SHA-256 checks, commit through `pipeline.stage_commit`. It touches the host in three places only: `check_connection` and the load probe in preflight, `rsync.pull_files` in transfer, and hooks. | Reuse it. A provider flag `read_only = True` replaces those three with SFTP equivalents. No second catalog, no second commit path. |
| Artifact store, Restic, S3 | `pipeline.stage_commit` publishes to the verified area/restic; offsite replication and retention operate on snapshots. | Reused as is: an imported export is an ordinary snapshot with `application = {provider: "export_import", ...}`. |
| Backup groups, coverage | `services/groups.py`, `services/coverage.py` compute from sources and snapshots. | Reuse. Export sources are normal sources, so groups work; coverage gets one extra method, `export_import`, and a distinction between configured, discovered and confirmed. |
| Scheduler, workers | Sources carry schedules; `claim_next` applies per-server policy; job kinds exempt from the one-active-job index are listed in `NON_EXCLUSIVE_KINDS`. | Reuse. `export_discovery` becomes a new exempt kind (migration 0010 recreates the index, as 0009 did). |
| Notifications | `monitoring/notify.py` `EVENTS` map with dedup keys. | Add the export events. |
| Frontend | React/Vite; Infrastructure page, `ServerPanel`, wizards, `Chip` components. | Extend the existing registration dialog and server panel; one wizard page. |

## 2. Conflicts between the prompt and the code, and how they are resolved

1. **"Reuse existing encrypted SSH credential storage."** There is none; keys are 0600 files. Resolved by documenting the real state and by designing the threat model around key theft (the production side must stay safe even then).
2. **"Reuse the PostgreSQL / GitLab provider logic."** The existing providers need a remote shell by design. Resolved by a separate production-side toolkit that mirrors their rules, and a central `export_import` provider that reuses the stage engine. Manifest conventions (`DATABASE_LOGICAL`, artifact names, SHA-256) are kept compatible.
3. **Docker discovery in export mode.** Impossible without remote commands. Resolved by treating the published inventory as the only source of truth for "configured", and never claiming discovery.
4. **Remote cleanup.** The engine removes remote artifacts after commit. In export mode this is disabled: Backup Center must never delete remote data; local retention is the producer's decision.
5. **Triggering a backup.** The existing "Run backup" generates remotely. For export sources the same job means "import the next completed export". The UI says so and never offers "run production backup".

## 3. Reuse summary

Reused: stage engine, transfer checkpoints, checksum and commit path, snapshot catalog, restic/S3/retention, verification and restore tests, groups, coverage, scheduler, notifications, host-key tooling, secrets directory.
New: production toolkit (`tools/backup-export`), `providers/export/` (manifest validation, SFTP client, catalog), the `export_import` provider, `ssh.mode`, migration 0010, export APIs and UI.

# Logs and diagnostics

## On the production server

| Question | Command |
|---|---|
| Is everything installed and safe? | `sudo backup-export doctor` (grouped; `--source <id>` narrows; `--json` for scripts; `--no-sshd` skips the sshd section) |
| Would a run succeed? | `sudo backup-export preflight --source <id>` (does not start a backup) |
| Is a source enabled? | `sudo backup-export validate-config` |
| What are the unit names and timer state? | `sudo backup-export schedule` and `systemctl list-timers 'backup-export-*'` |
| What did the last runs say? | `sudo journalctl -u backup-export-<id>.service --since '1 day ago'` |
| What is published? | `sudo backup-export list`; verify one: `cd <export dir> && sha256sum -c checksums.sha256` |
| What does Backup Center see? | `sudo cat /var/lib/backup-export/sftp-root/exports/status/health.json` |
| Who connected over SFTP? | `sudo journalctl -u ssh --since today \| grep backup-export` (the system's auth log) |

All CLI commands: [CLI reference](REF_CLI.md). Error codes: [error codes](REF_ERROR_CODES.md).

## On Backup Center

*Jobs* shows every discovery, import and connection test with its log; the export row shows the error code and message of a failed import; the source page shows what the server reported and when. Logs never contain passwords, private keys or GitLab secrets: credentials are passed by environment name, manifests carry none, and status documents are reduced to a closed set of fields.

## When asking for help

Provide: `sudo backup-export --version`, the output of `sudo backup-export doctor` and `validate-config`, and the journal lines from `[1/7]` to the error. Do not paste credential files or private keys.

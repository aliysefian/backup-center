# Reference: security controls

What is enforced, where, and how it is checked. "Tested" means automated tests run against the real component (a real `sshd` in a container for the SSH rows); nothing here is merely asserted.

| Control | Enforced by | Verified by |
|---|---|---|
| The account has no shell, no password, no sudo, no Docker group, no extra group | `install.sh` | `backup-export doctor` (Installation) and the installer test |
| Only public-key login; no forwarding, tunnel, PTY, agent, X11 | `sshd_config.d/50-backup-export.conf`, key option `restrict` | `doctor` (SSH security: `sshd -T`), real-sshd tests |
| No command execution | `ForceCommand internal-sftp -R` | Real-sshd tests: `id`, `/bin/sh`, `docker`, `sudo`, `cat` all refused |
| SFTP is read-only | `internal-sftp -R` **and** root-owned tree with no write permission for the account | Tests run a second sshd **without** `-R` to prove the filesystem layer holds alone: put, rm, rename, mkdir, chmod, ln -s, chown all fail |
| Chroot confinement | `ChrootDirectory`; every chroot path component root-owned and not group/other writable | `doctor`; tests: `/etc`, credentials, staging, state are not reachable |
| Other local users cannot read exports | Export tree `root:backup-export`, directories 0750, files 0640 | `doctor` (`published exports are not readable by other local users`) |
| Credentials only on the server | `/etc/backup-export/credentials` root 0700; files 0600, never symlinks; passed by environment name, never in arguments | `doctor`; tests check no secret appears in any `docker` argument list |
| Key pinned to Backup Center's address | `from="ADDR"` in the authorized key | Test: connecting from another address is refused |
| Host identity | Per-source `known_hosts`, `StrictHostKeyChecking=yes`; approval needs the fingerprint you read on the server; a mismatch is a security event, never retried | Tests: wrong host key refused; approval refused for a different fingerprint |
| No remote command from Backup Center | The SSH client and rsync refuse in this mode; the SFTP client only sends `ls`, `get`, `reget`; hooks rejected; the PostgreSQL tunnel guarded | Unit tests of each guard |
| Published exports are complete and immutable | Build in private staging, one atomic `rename`, never overwritten, unlisted files never published | Tests incl. concurrent publication with one winner and no partial export visible |
| Manifests and status documents are untrusted input | Size-bounded; schema, ids, names, sizes validated; status reduced to known fields; paths never taken from them | Hostile-input tests (traversal, huge, malformed, wrong server id) |
| A changed export is refused | Manifest checksum and artifact sizes checked before and after the download | Tests |
| Local retention cannot be driven by Backup Center | Retention is local; no acknowledgement is read | Retention tests |
| Optional encryption | `age` to public recipients; fail closed if missing | Tested with a stand-in for `age` only |

## Residual risks (accepted and documented)

* A stolen key can **download** every published export: read-only protects the server, not the confidentiality of exports. Use `from=` pinning, `restrict`, and `age` encryption.
* `include_secrets`, `config_files` with TLS or SSH keys, and `globals_role_passwords` put credentials into exports.
* Central storage is not protected by read-only SFTP: use immutable or offsite repositories.
* The producer runs as root with Docker access; it accepts no input from Backup Center, but a compromised production server is out of scope.
* Repeated downloads consume bandwidth and sessions (`MaxSessions 4`, network limits are yours to set).
* Exports kept locally are lost with the server unless imported; they are bounded by retention.
* Backup Center stores its SSH keys as 0600 files under its data directory, **not encrypted at rest**.
* Legacy Standard SSH access stays valid until you revoke it on the server.

Full model: [threat model](read-only-export-threat-model.md).

# backup-export

The production-side half of Backup Center's **Read-only Backup Export**: a small local tool that generates PostgreSQL, GitLab and file backups on the
server, validates them, and publishes only finished ones (atomically) into a directory that a restricted, chrooted, read-only SFTP account can read.
It listens on nothing and accepts no input from Backup Center.

Full documentation: [docs/READ_ONLY_EXPORT.md](../../docs/READ_ONLY_EXPORT.md). Threat model: [docs/security/](../../docs/security/).

```text
install.sh / uninstall.sh   idempotent installer; never enables timers, never reloads an invalid sshd configuration
backup-export               CLI: validate-config | run | retention | status | list | doctor | render-systemd
bexport/                    config, providers (postgresql, gitlab, files), publish, manifest, retention, status, systemd, doctor
config/config.example.yaml  annotated example
sshd/50-backup-export.conf  the OpenSSH drop-in (Match User backup-export, chroot, internal-sftp -R)
release.sh                  reproducible release package + sha256 (+ optional OpenSSH signature)
tests/                      unit tests; Docker tests (BC_DOCKER_TESTS=1) incl. a real sshd in a container
```

Requires: Ubuntu/Debian, `python3` (>= 3.10) with `python3-yaml`, OpenSSH server, `flock`, and `docker` for PostgreSQL/GitLab sources. Optional: `age`.

Run the tests from the repository root: `.venv/bin/pytest tools/backup-export/tests` (add `BC_DOCKER_TESTS=1` for the Docker tests; they need `postgres:16-alpine` and `alpine` locally and, once, network access to build `ubuntu:24.04` with sshd).

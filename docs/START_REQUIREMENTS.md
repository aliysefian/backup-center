# System requirements

## Production server (Read-only Backup Export)

| Need | Detail |
|---|---|
| OS | Ubuntu or Debian (the installer refuses others). Tested on Ubuntu 24.04 |
| Init | systemd (timers and units) |
| SSH | `openssh-server`; `/etc/ssh/sshd_config` must contain `Include /etc/ssh/sshd_config.d/*.conf` (default on current Ubuntu and Debian) |
| Python | `python3` 3.10 or newer and `python3-yaml` (`sudo apt install python3 python3-yaml`) |
| Tools | `flock` (util-linux), `sha256sum`, `tar` |
| Docker | Only for PostgreSQL and GitLab sources: the Docker CLI and a running daemon |
| Disk | Room for the export copies: see the [capacity calculator](OPS_STORAGE_RETENTION.md) |
| Access | An administrator with `sudo`. No credentials of the production server are ever given to Backup Center |

## Backup Center server

The standard Backup Center stack (Docker Compose); see [Installation](INSTALLATION.md). It needs outbound SSH to the production server's SSH port, `sftp` and `ssh-keygen` (in the standard image), and storage for the imported backups.

## Network

Backup Center connects **to** the production server's SSH port. Nothing connects to Backup Center from the production server. Pin the key to Backup Center's address as the production server sees it (with Docker or NAT, the host's public address).

## Versions this was tested with

Toolkit tests ran on Ubuntu 24.04 with OpenSSH 9.6 and PostgreSQL 16; the GitLab path was tested against a stand-in container, **not a real GitLab**. Other versions should work but were not tested.

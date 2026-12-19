#!/usr/bin/env bash
# Removes the toolkit and the SFTP account's access. Backup artifacts and the configuration are KEPT unless you ask otherwise.
set -euo pipefail
USER_NAME=backup-export
PURGE_USER=0; PURGE_DATA=0
for a in "$@"; do case "$a" in --purge-user) PURGE_USER=1;; --purge-data) PURGE_DATA=1;; *) echo "usage: uninstall.sh [--purge-user] [--purge-data]"; exit 2;; esac; done
[ "$(id -u)" -eq 0 ] || { echo "run as root" >&2; exit 1; }
say() { printf '==> %s\n' "$*"; }
for u in $(systemctl list-unit-files 'backup-export-*' --no-legend 2>/dev/null | awk '{print $1}'); do systemctl disable --now "$u" 2>/dev/null || true; rm -f "/etc/systemd/system/$u"; done
systemctl daemon-reload 2>/dev/null || true
rm -f /etc/ssh/authorized_keys/$USER_NAME            # revokes the key first: nobody can log in any more
if [ -e /etc/ssh/sshd_config.d/50-backup-export.conf ]; then
  rm -f /etc/ssh/sshd_config.d/50-backup-export.conf
  if sshd -t; then systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null || say "reload sshd yourself"; else echo "sshd -t failed after removal: NOT reloading" >&2; fi
fi
rm -rf /usr/local/libexec/backup-export /usr/local/sbin/backup-export
say "removed the toolkit, units, key and sshd drop-in. Kept: /var/lib/backup-export (exports, state), /etc/backup-export (configuration, credentials)"
if [ "$PURGE_USER" = 1 ]; then userdel "$USER_NAME" 2>/dev/null || true; groupdel "$USER_NAME" 2>/dev/null || true; say "removed the account"; fi
if [ "$PURGE_DATA" = 1 ]; then
  read -r -p "Type DELETE to remove ALL exports and the configuration: " ans
  [ "$ans" = DELETE ] && rm -rf /var/lib/backup-export /etc/backup-export && say "data removed" || say "not confirmed: nothing deleted"
fi

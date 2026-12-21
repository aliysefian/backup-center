#!/usr/bin/env bash
# Installs the backup-export toolkit and the restricted read-only SFTP account. Idempotent. Run as root, from an UNPACKED, VERIFIED release.
# It never enables backup timers, never touches containers, never changes administrator SSH access, and never reloads sshd if the
# configuration does not validate.
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
USER_NAME=backup-export
BASE=/var/lib/backup-export
LIBEXEC=/usr/local/libexec/backup-export
ETC=/etc/backup-export
SSHD_DROPIN=/etc/ssh/sshd_config.d/50-backup-export.conf
AUTH_DIR=/etc/ssh/authorized_keys
PUBKEY_FILE=""
FROM_IP=""
RELOAD=1

usage() { echo "usage: sudo ./install.sh [--pubkey-file FILE] [--from-ip ADDRESS_OR_CIDR] [--no-reload]"; exit 2; }
while [ $# -gt 0 ]; do
  case "$1" in
    --pubkey-file) PUBKEY_FILE="${2:-}"; shift 2 ;;
    --from-ip) FROM_IP="${2:-}"; shift 2 ;;
    --no-reload) RELOAD=0; shift ;;
    -h|--help) usage ;;
    *) usage ;;
  esac
done

say() { printf '==> %s\n' "$*"; }
die() { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
[ "$(id -u)" -eq 0 ] || die "run as root (sudo)"

# ---- 1. platform and dependencies
. /etc/os-release 2>/dev/null || die "cannot read /etc/os-release"
case "${ID:-}${ID_LIKE:-}" in *ubuntu*|*debian*) ;; *) die "supported: Ubuntu and Debian (found ${ID:-unknown})";; esac
for c in python3 sshd ssh-keygen flock sha256sum tar; do command -v "$c" >/dev/null 2>&1 || die "missing dependency: $c (apt install openssh-server python3 python3-yaml coreutils util-linux tar)"; done
python3 -c 'import yaml' 2>/dev/null || die "missing python3-yaml (apt install python3-yaml)"
python3 -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)' || die "python3 >= 3.10 required"
command -v docker >/dev/null 2>&1 || say "WARNING: docker not found; PostgreSQL and GitLab exports need it (file exports work without)"
grep -Eqs '^\s*Include\s+/etc/ssh/sshd_config\.d/' /etc/ssh/sshd_config || die "/etc/ssh/sshd_config has no 'Include /etc/ssh/sshd_config.d/*.conf'; add it (or merge sshd/50-backup-export.conf by hand) and re-run. Nothing was changed."

# ---- 2. dedicated account: own group, no shell, no password, no extra groups
getent group "$USER_NAME" >/dev/null || groupadd --system "$USER_NAME"
if ! id "$USER_NAME" >/dev/null 2>&1; then
  useradd --system --gid "$USER_NAME" --no-create-home --home-dir "$BASE/sftp-root" --shell /usr/sbin/nologin --comment "read-only backup export" "$USER_NAME"
  say "created account $USER_NAME"
fi
usermod --shell /usr/sbin/nologin "$USER_NAME"
usermod -p '*' "$USER_NAME"            # no password can ever match; key authentication still works (unlike '!' on some PAM setups)
for g in $(id -nG "$USER_NAME"); do [ "$g" = "$USER_NAME" ] || die "$USER_NAME is a member of group $g: remove it (gpasswd -d $USER_NAME $g) and re-run"; done

# ---- 3. directories: every component of the chroot is root-owned and not group/other writable
install -d -m 0755 -o root -g root "$BASE"
# the SFTP account reads the export tree through its GROUP only: no other local user, service or container can read dumps or secrets
install -d -m 0750 -o root -g "$USER_NAME" "$BASE/sftp-root" "$BASE/sftp-root/exports" "$BASE/sftp-root/exports/status"
find "$BASE/sftp-root/exports" -mindepth 1 -type d -exec chgrp "$USER_NAME" {} + -exec chmod 0750 {} + 2>/dev/null || true
find "$BASE/sftp-root/exports" -type f -exec chgrp "$USER_NAME" {} + -exec chmod 0640 {} + 2>/dev/null || true
install -d -m 0700 -o root -g root "$BASE/private-staging" "$BASE/state"
install -d -m 0700 -o root -g root "$ETC" "$ETC/credentials"
for d in "$BASE" "$BASE/sftp-root" "$BASE/sftp-root/exports"; do
  [ "$(stat -c %u "$d")" = 0 ] && [ -z "$(find "$d" -maxdepth 0 -perm /022)" ] || die "$d must be root-owned and not group/other writable"
done
p="$BASE/sftp-root"; while [ "$p" != "/" ]; do
  [ "$(stat -c %u "$p")" = 0 ] && [ -z "$(find "$p" -maxdepth 0 -perm /022)" ] || die "chroot path component $p is not root-owned/non-writable; OpenSSH would refuse the chroot"
  p="$(dirname "$p")"
done
[ "$(stat -c %d "$BASE/private-staging")" = "$(stat -c %d "$BASE/sftp-root/exports")" ] || die "private-staging and exports are on different filesystems: atomic publication needs the same filesystem"

# ---- 4. toolkit (root-owned, not writable by anyone else)
install -d -m 0755 -o root -g root "$LIBEXEC" "$LIBEXEC/bexport" "$LIBEXEC/bexport/providers"
install -m 0755 -o root -g root "$SRC/backup-export" "$LIBEXEC/backup-export"
for f in "$SRC"/bexport/*.py; do install -m 0644 -o root -g root "$f" "$LIBEXEC/bexport/$(basename "$f")"; done
for f in "$SRC"/bexport/providers/*.py; do install -m 0644 -o root -g root "$f" "$LIBEXEC/bexport/providers/$(basename "$f")"; done
install -m 0644 -o root -g root "$SRC/config/config.example.yaml" "$ETC/config.example.yaml"
if [ ! -e "$ETC/config.yaml" ]; then install -m 0600 -o root -g root "$SRC/config/config.example.yaml" "$ETC/config.yaml"; say "wrote $ETC/config.yaml from the example: REVIEW IT before enabling anything"; fi
ln -sfn "$LIBEXEC/backup-export" /usr/local/sbin/backup-export

# ---- 5. authorized key (root-controlled, outside any home directory)
install -d -m 0755 -o root -g root "$AUTH_DIR"
if [ -n "$PUBKEY_FILE" ]; then
  [ -r "$PUBKEY_FILE" ] || die "cannot read $PUBKEY_FILE"
  [ "$(wc -l < "$PUBKEY_FILE")" -le 1 ] || die "$PUBKEY_FILE must contain exactly one public key"
  ssh-keygen -l -f "$PUBKEY_FILE" >/dev/null 2>&1 || die "$PUBKEY_FILE is not a valid OpenSSH public key"
  grep -Eq '^(ssh-ed25519|sk-ssh-ed25519|ecdsa-sha2-|ssh-rsa) ' "$PUBKEY_FILE" || die "unsupported key type"
  opts="restrict"
  if [ -n "$FROM_IP" ]; then printf '%s' "$FROM_IP" | grep -Eq '^[0-9a-fA-F:.,/*!?]+$' || die "invalid --from-ip"; opts="from=\"$FROM_IP\",restrict"; fi
  tmp="$(mktemp)"; printf '%s %s\n' "$opts" "$(cat "$PUBKEY_FILE")" > "$tmp"
  install -m 0644 -o root -g root "$tmp" "$AUTH_DIR/$USER_NAME"; rm -f "$tmp"
  say "installed the key (fingerprint: $(ssh-keygen -l -f "$PUBKEY_FILE" | awk '{print $2}'))"
else
  [ -e "$AUTH_DIR/$USER_NAME" ] || say "no key installed yet: re-run with --pubkey-file <key>.pub (without a key nobody can log in as $USER_NAME)"
fi

# ---- 6. sshd: validate BEFORE it can take effect; restore on failure; never reload an invalid configuration
[ -d /run/sshd ] || install -d -m 0755 -o root -g root /run/sshd   # the privilege-separation directory sshd -t insists on (normally created by the service)
backup=""
[ -e "$SSHD_DROPIN" ] && { backup="$(mktemp)"; cp -p "$SSHD_DROPIN" "$backup"; }
install -m 0644 -o root -g root "$SRC/sshd/50-backup-export.conf" "$SSHD_DROPIN"
if ! sshd_err="$(sshd -t 2>&1)"; then
  printf '%s\n' "$sshd_err" >&2
  if [ -n "$backup" ]; then cp -p "$backup" "$SSHD_DROPIN"; else rm -f "$SSHD_DROPIN"; fi
  die "sshd rejected the configuration; the previous state was restored and sshd was NOT reloaded"
fi
[ -z "$backup" ] || rm -f "$backup"
eff="$(sshd -T -C "user=$USER_NAME,host=localhost,addr=127.0.0.1" | tr 'A-Z' 'a-z')"
echo "$eff" | grep -q '^forcecommand internal-sftp -r' || die "effective sshd configuration does not force 'internal-sftp -R' for $USER_NAME (is another Match block overriding it?): sshd was NOT reloaded"
if [ "$RELOAD" = 1 ]; then
  if systemctl reload ssh 2>/dev/null || systemctl reload sshd 2>/dev/null; then say "sshd reloaded (administrator sessions are not affected)"; else say "could not reload sshd automatically: reload it yourself (systemctl reload ssh)"; fi
else say "--no-reload: reload sshd yourself"; fi

# ---- 7. what is NOT done
cat <<MSG

Installed. Nothing is scheduled and nothing was started. The account $USER_NAME was created by this installer: do not create it by hand.
Next (all on THIS server, as root):
  1. Edit $ETC/config.yaml: every source you want must say "enabled: true" (the example ships GitLab as false).
     Database passwords go in $ETC/credentials/<credential_ref> (root, mode 0600), never in config.yaml.
  2. backup-export validate-config               # lists every source and whether it is enabled
  3. backup-export preflight                     # finds predictable failures BEFORE a long backup
  4. backup-export run --source <source-id>      # one export by hand; you see stages [1/7] .. [7/7]
  5. backup-export render-systemd                # writes the units and PRINTS the exact commands to enable them
  6. backup-export doctor                        # the same checks, grouped, also inside the systemd sandbox
Documentation: https://aliysefian.github.io/backup-center/#/docs/tutorial-read-only-export
MSG
if [ -n "${PUBKEY_FILE}" ] || [ -e "$AUTH_DIR/$USER_NAME" ]; then
  say "diagnostics:"; backup-export --config "$ETC/config.yaml" doctor || say "doctor reported problems (see above)"
fi

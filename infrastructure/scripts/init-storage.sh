#!/usr/bin/env bash
# Prepare BACKUP_ROOT and generate secrets. Idempotent: never overwrites existing data or secrets.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "$0")/../.." && pwd)"
ENV_FILE="${ENV_FILE:-$ROOT_DIR/.env}"
[ -f "$ENV_FILE" ] || { cp "$ROOT_DIR/.env.example" "$ENV_FILE"; echo "created $ENV_FILE from .env.example"; }
set -a; . "$ENV_FILE"; set +a

: "${BACKUP_ROOT:?BACKUP_ROOT is not set in $ENV_FILE}"
case "$BACKUP_ROOT" in /*) ;; *) echo "BACKUP_ROOT must be an absolute path" >&2; exit 1;; esac
[ "$BACKUP_ROOT" != "/" ] || { echo "refusing BACKUP_ROOT=/" >&2; exit 1; }

# Containers run as BC_UID:BC_GID. Default to the invoking user so no root is needed.
WANT_UID="${BC_UID:-$(id -u)}"; WANT_GID="${BC_GID:-$(id -g)}"
if [ "$(id -u)" != "0" ] && { [ "$WANT_UID" != "$(id -u)" ]; }; then
  echo "BC_UID=$WANT_UID differs from your uid $(id -u); re-run with sudo or set BC_UID=$(id -u) in $ENV_FILE" >&2; exit 1
fi

# Fail safe on missing external mounts: if BACKUP_ROOT is meant to be a mount point, require it.
# (set REQUIRE_MOUNTPOINT=true in .env for dedicated disks)
if [ "${REQUIRE_MOUNTPOINT:-false}" = "true" ] && ! mountpoint -q "$BACKUP_ROOT"; then
  echo "BACKUP_ROOT=$BACKUP_ROOT is not a mount point (REQUIRE_MOUNTPOINT=true). Mount your disk first." >&2; exit 1
fi

umask 077
for d in data staging verified quarantine repositories logs exports recovery; do
  mkdir -p "$BACKUP_ROOT/$d"
  [ "$(id -u)" = "0" ] && chown "$WANT_UID:$WANT_GID" "$BACKUP_ROOT/$d"
  owner="$(stat -c %u "$BACKUP_ROOT/$d")"
  [ "$owner" = "$WANT_UID" ] || { echo "ERROR: $BACKUP_ROOT/$d is owned by uid $owner, containers run as $WANT_UID" >&2; exit 1; }
  chmod 700 "$BACKUP_ROOT/$d"
  [ -f "$BACKUP_ROOT/$d/.backup-center-marker" ] || echo "backup-center storage marker - do not delete" > "$BACKUP_ROOT/$d/.backup-center-marker"
done
chmod 755 "$BACKUP_ROOT" 2>/dev/null || true

# staging and verified must share a filesystem for atomic publication
[ "$(stat -c %d "$BACKUP_ROOT/staging")" = "$(stat -c %d "$BACKUP_ROOT/verified")" ] || { echo "ERROR: staging and verified are on different filesystems" >&2; exit 1; }

# secrets live OUTSIDE BACKUP_ROOT (keep them out of backup artifacts) in ./secrets
S="$ROOT_DIR/secrets"; mkdir -p "$S/sources"; chmod 700 "$S" "$S/sources"
gen() { [ -s "$S/$1" ] || { head -c 48 /dev/urandom | base64 | tr -d '\n=+/' | head -c 48 > "$S/$1"; chmod 600 "$S/$1"; echo "generated secrets/$1"; NEW_SECRET=1; }; }
NEW_SECRET=0
gen restic_password; gen manifest_signing_key; gen restore_db_password
# Independent offsite encryption key; existing installs receive one on the next init run.
if [ ! -s "$S/offsite_key" ]; then
  head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n' > "$S/offsite_key"
  chmod 600 "$S/offsite_key"
  echo "generated secrets/offsite_key"
  NEW_SECRET=1
fi
[ "$(id -u)" = "0" ] && chown -R "$WANT_UID:$WANT_GID" "$S"

# persist uid/gid in .env
for kv in "BC_UID=$WANT_UID" "BC_GID=$WANT_GID"; do
  k="${kv%%=*}"; grep -q "^$k=" "$ENV_FILE" && sed -i "s|^$k=.*|$kv|" "$ENV_FILE" || echo "$kv" >> "$ENV_FILE"
done

free_kb=$(df -Pk "$BACKUP_ROOT" | awk 'NR==2{print $4}')
echo "storage ready at $BACKUP_ROOT (free: $((free_kb/1024)) MiB, owner uid $WANT_UID)"
if [ "$NEW_SECRET" = "1" ]; then
cat <<MSG

*** IMPORTANT ***
secrets/restic_password encrypts your backup repositories. If it is lost the backups are UNRECOVERABLE.
Store a copy of secrets/restic_password, secrets/manifest_signing_key, and secrets/offsite_key in a password manager or safe,
separate from this server (see docs/DISASTER_RECOVERY.md).
MSG
fi

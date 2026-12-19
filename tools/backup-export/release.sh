#!/usr/bin/env bash
# Builds a versioned, verifiable release package of the toolkit: backup-export-<version>.tar.gz + .sha256 (+ .sig with --sign-key).
# Verification does not need curl|bash: download, check the checksum against the value published with the GitHub release,
# optionally verify the OpenSSH signature, unpack, read, then run install.sh.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
VERSION="$(python3 -c 'import re;print(re.search(r"VERSION = \"(.+)\"", open("bexport/__init__.py").read()).group(1))')"
OUT="${1:-dist}"; SIGN_KEY=""
[ "${2:-}" = "--sign-key" ] && SIGN_KEY="${3:-}"
mkdir -p "$OUT"
NAME="backup-export-$VERSION"
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime='2026-01-01 00:00:00Z' -czf "$OUT/$NAME.tar.gz" \
    --transform "s,^\.,$NAME," --exclude='__pycache__' --exclude='tests' --exclude='dist' --exclude='.pytest_cache' .
( cd "$OUT" && sha256sum "$NAME.tar.gz" > "$NAME.tar.gz.sha256" )
[ -z "$SIGN_KEY" ] || ssh-keygen -Y sign -f "$SIGN_KEY" -n backup-export-release "$OUT/$NAME.tar.gz"
echo "$OUT/$NAME.tar.gz"; cat "$OUT/$NAME.tar.gz.sha256"

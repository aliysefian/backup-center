#!/usr/bin/env bash
# Builds a versioned, verifiable release package of the toolkit: backup-export-<version>.tar.gz + .sha256 (+ .sig with --sign-key).
# Usage (from anywhere): bash tools/backup-export/release.sh [OUTPUT_DIR] [--sign-key KEY]     OUTPUT_DIR is relative to YOUR current directory.
# The package is reproducible: the same sources always give a byte-identical file, whatever directory the output goes to.
set -euo pipefail
CALLER="$PWD"
cd "$(dirname "${BASH_SOURCE[0]}")"
OUT_ARG="dist"; SIGN_KEY=""
while [ $# -gt 0 ]; do
  case "$1" in
    --sign-key) SIGN_KEY="${2:-}"; shift 2 ;;
    *) OUT_ARG="$1"; shift ;;
  esac
done
case "$OUT_ARG" in /*) OUT="$OUT_ARG" ;; *) OUT="$CALLER/$OUT_ARG" ;; esac
VERSION="$(python3 -c 'import re;print(re.search(r"VERSION = \"(.+)\"", open("bexport/__init__.py").read()).group(1))')"
NAME="backup-export-$VERSION"
TMP="$(mktemp -d)"; trap 'rm -rf "$TMP"' EXIT      # the archive is written OUTSIDE the tree, so it can never contain itself or an earlier build
tar --sort=name --owner=0 --group=0 --numeric-owner --mtime='2026-01-01 00:00:00Z' -czf "$TMP/$NAME.tar.gz" \
    --transform "s,^\.,$NAME," --exclude='__pycache__' --exclude='tests' --exclude='./dist*' --exclude='.pytest_cache' .
mkdir -p "$OUT"
cp "$TMP/$NAME.tar.gz" "$OUT/$NAME.tar.gz"
( cd "$OUT" && sha256sum "$NAME.tar.gz" > "$NAME.tar.gz.sha256" )
[ -z "$SIGN_KEY" ] || ssh-keygen -Y sign -f "$SIGN_KEY" -n backup-export-release "$OUT/$NAME.tar.gz"
echo "$OUT/$NAME.tar.gz"; cat "$OUT/$NAME.tar.gz.sha256"

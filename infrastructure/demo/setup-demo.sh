#!/usr/bin/env bash
# Generate TEST-ONLY credentials for the demo environment (SSH keypair, host key, DB password).
set -euo pipefail
cd "$(dirname "$0")/../.."
D=secrets/demo; S=secrets/sources
mkdir -p "$D/host_keys" "$D/keys" "$S"; chmod 700 secrets "$D" "$D/host_keys" "$D/keys" "$S"
[ -f "$D/host_keys/ssh_host_ed25519_key" ] || ssh-keygen -q -t ed25519 -N "" -C demo-host -f "$D/host_keys/ssh_host_ed25519_key"
[ -f "$S/demo_ssh_key" ] || ssh-keygen -q -t ed25519 -N "" -C demo-backup-center -f "$S/demo_ssh_key"
cp "$S/demo_ssh_key.pub" "$D/keys/authorized_keys"
[ -s "$D/keys/pg_password" ] || { head -c 24 /dev/urandom | base64 | tr -d '\n=+/' > "$D/keys/pg_password"; }
cp "$D/keys/pg_password" "$S/demo_pg_password"
# known_hosts for the demo server as the worker will address it (compose service name demo-prod)
echo "demo-prod $(cut -d' ' -f1,2 "$D/host_keys/ssh_host_ed25519_key.pub")" > "$S/demo_known_hosts"
chmod 600 "$S"/demo_* "$D"/keys/* "$D"/host_keys/*
chmod 644 "$D/keys/authorized_keys"
echo "demo credentials generated in secrets/demo and secrets/sources (TEST ONLY)"

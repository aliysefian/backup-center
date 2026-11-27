#!/usr/bin/env bash
# Create a self-signed certificate for TESTING the TLS overlay (use a real CA certificate in production).
set -euo pipefail
cd "$(dirname "$0")/../.."
mkdir -p secrets/tls && chmod 700 secrets/tls
CN="${1:-localhost}"
openssl req -x509 -newkey rsa:3072 -nodes -days 365 -subj "/CN=$CN" -addext "subjectAltName=DNS:$CN,IP:127.0.0.1" \
  -keyout secrets/tls/privkey.pem -out secrets/tls/fullchain.pem 2>/dev/null
chmod 644 secrets/tls/privkey.pem secrets/tls/fullchain.pem   # the nginx user (uid 101) must read them
echo "wrote secrets/tls/{fullchain,privkey}.pem for CN=$CN"

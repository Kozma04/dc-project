#!/usr/bin/env bash
# Local CA + broker certificate for the TLS comparison (development use only).
#   scripts/gen_certs.sh           create mosquitto/certs/{ca.crt,server.crt,server.key} if missing
#   scripts/gen_certs.sh --force   recreate them
# The broker certificate is valid for the names the clients use: "mosquitto"
# (Compose service name), "localhost" and 127.0.0.1.
# The private keys never leave this machine and are ignored by git.
set -Eeuo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

DIR=mosquitto/certs
DAYS="${CERT_DAYS:-365}"
mkdir -p "$DIR"

if [[ "${1:-}" != "--force" && -s "$DIR/ca.crt" && -s "$DIR/server.crt" && -s "$DIR/server.key" ]]; then
    echo "certificates already exist in $DIR (use --force to recreate)"
    exit 0
fi
command -v openssl >/dev/null 2>&1 || { echo "ERROR: openssl not found (sudo apt install -y openssl)" >&2; exit 1; }

TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT

# 1. certificate authority (RSA 2048, self-signed)
openssl req -x509 -newkey rsa:2048 -nodes -sha256 -days "$DAYS" \
    -keyout "$DIR/ca.key" -out "$DIR/ca.crt" \
    -subj "/O=dc-project/CN=dc-project local CA" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -addext "subjectKeyIdentifier=hash" 2>/dev/null

# 2. broker key + signing request
openssl req -newkey rsa:2048 -nodes -sha256 \
    -keyout "$DIR/server.key" -out "$TMP/server.csr" \
    -subj "/O=dc-project/CN=mosquitto" 2>/dev/null

# 3. broker certificate signed by the CA, with subject alternative names
cat > "$TMP/ext.cnf" <<EXT
basicConstraints=CA:FALSE
keyUsage=digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectKeyIdentifier=hash
authorityKeyIdentifier=keyid
subjectAltName=DNS:mosquitto,DNS:localhost,IP:127.0.0.1
EXT
openssl x509 -req -in "$TMP/server.csr" -CA "$DIR/ca.crt" -CAkey "$DIR/ca.key" \
    -CAcreateserial -out "$DIR/server.crt" -days "$DAYS" -sha256 -extfile "$TMP/ext.cnf" 2>/dev/null

# The broker runs as the unprivileged user "mosquitto" inside its container and
# must be able to read the key through the read-only bind mount.
chmod 644 "$DIR/ca.crt" "$DIR/server.crt" "$DIR/server.key"
chmod 600 "$DIR/ca.key"
rm -f "$DIR/ca.srl"

openssl verify -CAfile "$DIR/ca.crt" "$DIR/server.crt"
echo "created: $DIR/ca.crt $DIR/server.crt $DIR/server.key"
openssl x509 -in "$DIR/server.crt" -noout -subject -enddate -ext subjectAltName | sed 's/^/  /'

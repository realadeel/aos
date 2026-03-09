#!/bin/bash
# Generate RAUC signing keys for development.
# Keys are stored outside the repo in ~/.agentos/rauc-keys/
# Run this once on the build host before the first bitbake.
set -euo pipefail

KEYDIR="${HOME}/.agentos/rauc-keys"
mkdir -p "${KEYDIR}"

if [ -f "${KEYDIR}/ca.cert.pem" ]; then
    echo "Keys already exist in ${KEYDIR}"
    echo "  ca.cert.pem  (CA certificate — install on device)"
    echo "  ca.key.pem   (CA private key — keep secret)"
    echo "  signing.cert.pem  (signing certificate — used by bitbake)"
    echo "  signing.key.pem   (signing private key — used by bitbake)"
    echo "Delete ${KEYDIR} and re-run to regenerate."
    exit 0
fi

echo "==> Generating RAUC signing keys in ${KEYDIR}..."

# CA key + self-signed cert (10 years)
openssl req -x509 -newkey rsa:4096 -nodes \
    -keyout "${KEYDIR}/ca.key.pem" \
    -out "${KEYDIR}/ca.cert.pem" \
    -days 3650 -subj "/CN=AgentOS Dev CA"

# Signing key + CSR
openssl req -newkey rsa:4096 -nodes \
    -keyout "${KEYDIR}/signing.key.pem" \
    -out "${KEYDIR}/signing.csr.pem" \
    -subj "/CN=AgentOS Dev Signing"

# Sign the signing cert with the CA
openssl x509 -req \
    -in "${KEYDIR}/signing.csr.pem" \
    -CA "${KEYDIR}/ca.cert.pem" \
    -CAkey "${KEYDIR}/ca.key.pem" \
    -CAcreateserial \
    -out "${KEYDIR}/signing.cert.pem" \
    -days 730

rm -f "${KEYDIR}/signing.csr.pem" "${KEYDIR}/ca.srl"

echo ""
echo "==> Keys generated:"
echo "  ${KEYDIR}/ca.cert.pem       — copy to meta-agentos-bsp-rpi/recipes-core/rauc-conf/files/"
echo "  ${KEYDIR}/ca.key.pem        — keep secret (never commit)"
echo "  ${KEYDIR}/signing.cert.pem  — referenced by RAUC_CERT_FILE in local.conf"
echo "  ${KEYDIR}/signing.key.pem   — referenced by RAUC_KEY_FILE in local.conf"
echo ""
echo "Add to local.conf on the build host:"
echo '  RAUC_KEY_FILE = "${HOME}/.agentos/rauc-keys/signing.key.pem"'
echo '  RAUC_CERT_FILE = "${HOME}/.agentos/rauc-keys/signing.cert.pem"'

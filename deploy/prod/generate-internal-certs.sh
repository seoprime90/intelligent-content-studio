#!/usr/bin/env bash
set -euo pipefail

# Generate internal-only ECDSA P-256 CA and TLS certs for Redis (`rediss://`)
# and MinIO (`MINIO_USE_SSL=true`) inside `icpe_prod_net`.
# Never commit the generated directory (`deploy/prod/certs/`) to Git.

OUT_DIR="${1:-deploy/prod/certs}"
DAYS="${INTERNAL_CERT_DAYS:-825}"

mkdir -p "${OUT_DIR}/redis" "${OUT_DIR}/minio/CAs"
chmod 755 "${OUT_DIR}" "${OUT_DIR}/redis" "${OUT_DIR}/minio" "${OUT_DIR}/minio/CAs"

if [[ ! -f "${OUT_DIR}/internal-ca.key" || ! -f "${OUT_DIR}/internal-ca.crt" ]]; then
  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 -out "${OUT_DIR}/internal-ca.key"
  openssl req -x509 -new -nodes -key "${OUT_DIR}/internal-ca.key" -sha256 -days 3650 \
    -subj "/CN=icpe-prod-internal-ca" \
    -addext "basicConstraints=critical,CA:TRUE" \
    -addext "keyUsage=critical,keyCertSign,cRLSign" \
    -out "${OUT_DIR}/internal-ca.crt"
  chmod 600 "${OUT_DIR}/internal-ca.key"
  chmod 644 "${OUT_DIR}/internal-ca.crt"
fi

_issue_leaf() {
  local name="$1"
  local san="$2"
  local key_path="$3"
  local crt_path="$4"
  local csr_path="${OUT_DIR}/${name}.csr"
  local ext_path="${OUT_DIR}/${name}.ext"

  openssl genpkey -algorithm EC -pkeyopt ec_paramgen_curve:prime256v1 -out "${key_path}"
  openssl req -new -key "${key_path}" -subj "/CN=${name}" -out "${csr_path}"
  cat > "${ext_path}" <<EOF
basicConstraints=CA:FALSE
keyUsage=critical,digitalSignature,keyEncipherment
extendedKeyUsage=serverAuth
subjectAltName=${san}
EOF
  openssl x509 -req -in "${csr_path}" -CA "${OUT_DIR}/internal-ca.crt" -CAkey "${OUT_DIR}/internal-ca.key" \
    -CAcreateserial -out "${crt_path}" -days "${DAYS}" -sha256 -extfile "${ext_path}"
  rm -f "${csr_path}" "${ext_path}"
  chmod 600 "${key_path}"
  chmod 644 "${crt_path}"
}

_issue_leaf "redis" "DNS:redis,DNS:localhost,IP:127.0.0.1" \
  "${OUT_DIR}/redis/redis.key" "${OUT_DIR}/redis/redis.crt"
cp "${OUT_DIR}/internal-ca.crt" "${OUT_DIR}/redis/internal-ca.crt"
chmod 644 "${OUT_DIR}/redis/internal-ca.crt"

_issue_leaf "minio" "DNS:minio,DNS:localhost,IP:127.0.0.1" \
  "${OUT_DIR}/minio/private.key" "${OUT_DIR}/minio/public.crt"
cp "${OUT_DIR}/internal-ca.crt" "${OUT_DIR}/minio/CAs/internal-ca.crt"
chmod 644 "${OUT_DIR}/minio/CAs/internal-ca.crt"

# Container services run as non-root UID 10001 (`icpe`) / UID 999 (`redis`).
# Keep private keys readable by container UIDs or adjust ownership on host during PROD-04.
echo "Generated internal CA and Redis/MinIO TLS certificates in ${OUT_DIR}."

#!/usr/bin/env bash
set -euo pipefail

# Non-destructive ICPE Production backup script (PostgreSQL + MinIO).
# Validates pg_dump with `pg_restore --list` before applying retention pruning.

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
ENV_FILE="${ENV_FILE:-.env.prod}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/icpe-prod}"
BACKUP_CONF="${BACKUP_CONF:-.backup.env}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
MINIO_VOLUME="${MINIO_VOLUME:-icpe-prod_icpe_prod_minio_data}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
STATUS_FILE="${BACKUP_DIR}/LAST_STATUS"

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "ERROR: ${ENV_FILE} not found." >&2
  exit 1
fi

_read_env_var() {
  local key="$1"
  local file="${2:-${ENV_FILE}}"
  local val
  [[ -f "${file}" ]] || return 0
  val="$(grep -E "^${key}=" "${file}" | tail -n 1 | cut -d= -f2- || true)"
  val="${val%\"}"
  val="${val#\"}"
  val="${val%\'}"
  val="${val#\'}"
  printf '%s' "${val}"
}

PG_USER="$(_read_env_var POSTGRES_USER)"
PG_DB="$(_read_env_var POSTGRES_DB)"
PG_USER="${PG_USER:-icpe_migrator}"
PG_DB="${PG_DB:-icpe_prod}"

BACKUP_ENCRYPTION_KEY_FILE="${BACKUP_ENCRYPTION_KEY_FILE:-$(_read_env_var BACKUP_ENCRYPTION_KEY_FILE "${BACKUP_CONF}")}"
BACKUP_REMOTE_TARGET="${BACKUP_REMOTE_TARGET:-$(_read_env_var BACKUP_REMOTE_TARGET "${BACKUP_CONF}")}"
BACKUP_REMOTE_SSH_KEY="${BACKUP_REMOTE_SSH_KEY:-$(_read_env_var BACKUP_REMOTE_SSH_KEY "${BACKUP_CONF}")}"
BACKUP_ALERT_WEBHOOK_URL="${BACKUP_ALERT_WEBHOOK_URL:-$(_read_env_var BACKUP_ALERT_WEBHOOK_URL "${BACKUP_CONF}")}"
CONF_RETENTION="$(_read_env_var BACKUP_RETENTION_DAYS "${BACKUP_CONF}")"
if [[ -n "${CONF_RETENTION}" ]]; then
  RETENTION_DAYS="${CONF_RETENTION}"
fi
# Optional rclone remote (e.g. Google Drive `icpe-gdrive:icpe-prod-backups`) for encrypted archives.
BACKUP_RCLONE_REMOTE="${BACKUP_RCLONE_REMOTE:-$(_read_env_var BACKUP_RCLONE_REMOTE "${BACKUP_CONF}")}"
BACKUP_RCLONE_RETENTION_DAYS="${BACKUP_RCLONE_RETENTION_DAYS:-$(_read_env_var BACKUP_RCLONE_RETENTION_DAYS "${BACKUP_CONF}")}"
BACKUP_RCLONE_RETENTION_DAYS="${BACKUP_RCLONE_RETENTION_DAYS:-30}"

mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"

_notify_failure() {
  local rc=$?
  local failed_ts
  failed_ts="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
  printf 'FAILED %s rc=%s\n' "${failed_ts}" "${rc}" > "${STATUS_FILE}" || true
  chmod 600 "${STATUS_FILE}" || true
  logger -t icpe-prod-backup -p user.err "ICPE production backup FAILED at ${failed_ts} (rc=${rc})" || true
  if [[ -n "${BACKUP_ALERT_WEBHOOK_URL}" ]]; then
    curl -fsS -m 10 -H "Content-Type: application/json" \
      -d "{\"text\":\"ICPE production backup FAILED at ${failed_ts} (rc=${rc})\"}" \
      "${BACKUP_ALERT_WEBHOOK_URL}" >/dev/null 2>&1 || true
  fi
}
trap _notify_failure ERR

PG_DUMP_FILE="${BACKUP_DIR}/icpe_prod_pg_${TS}.dump"
MINIO_ARCHIVE_FILE="${BACKUP_DIR}/icpe_prod_minio_${TS}.tar.gz"

echo "Starting PostgreSQL backup to ${PG_DUMP_FILE}..."
docker compose -f "${COMPOSE_FILE}" --env-file "${ENV_FILE}" exec -T postgres \
  pg_dump -U "${PG_USER}" -d "${PG_DB}" -Fc > "${PG_DUMP_FILE}"
chmod 600 "${PG_DUMP_FILE}"

if [[ ! -s "${PG_DUMP_FILE}" ]]; then
  echo "ERROR: PostgreSQL dump is empty: ${PG_DUMP_FILE}" >&2
  exit 1
fi

echo "Validating dump with pg_restore --list..."
docker compose -f "${COMPOSE_FILE}" --env-file "${ENV_FILE}" exec -T postgres \
  pg_restore --list < "${PG_DUMP_FILE}" >/dev/null

echo "Starting MinIO volume backup to ${MINIO_ARCHIVE_FILE}..."
docker run --rm \
  -v "${MINIO_VOLUME}:/data:ro" \
  -v "${BACKUP_DIR}:/backup" \
  -e "ARCHIVE_NAME=$(basename "${MINIO_ARCHIVE_FILE}")" \
  -e "HOST_UID=$(id -u)" \
  -e "HOST_GID=$(id -g)" \
  alpine:3.21 \
  sh -c 'tar -czf "/backup/${ARCHIVE_NAME}" -C /data . && chown "${HOST_UID}:${HOST_GID}" "/backup/${ARCHIVE_NAME}" && chmod 600 "/backup/${ARCHIVE_NAME}"'
chmod 600 "${MINIO_ARCHIVE_FILE}"

ENCRYPTED_STATUS="disabled"
if [[ -n "${BACKUP_ENCRYPTION_KEY_FILE}" ]]; then
  if [[ ! -s "${BACKUP_ENCRYPTION_KEY_FILE}" ]]; then
    echo "ERROR: BACKUP_ENCRYPTION_KEY_FILE missing or empty: ${BACKUP_ENCRYPTION_KEY_FILE}" >&2
    exit 1
  fi
  echo "Encrypting backup archives with AES-256-CBC (PBKDF2)..."
  openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt \
    -pass "file:${BACKUP_ENCRYPTION_KEY_FILE}" \
    -in "${PG_DUMP_FILE}" -out "${PG_DUMP_FILE}.enc"
  chmod 600 "${PG_DUMP_FILE}.enc"
  openssl enc -aes-256-cbc -pbkdf2 -iter 600000 -salt \
    -pass "file:${BACKUP_ENCRYPTION_KEY_FILE}" \
    -in "${MINIO_ARCHIVE_FILE}" -out "${MINIO_ARCHIVE_FILE}.enc"
  chmod 600 "${MINIO_ARCHIVE_FILE}.enc"
  ENCRYPTED_STATUS="enabled"
fi

REMOTE_STATUS="unconfigured"
if [[ -n "${BACKUP_REMOTE_TARGET}" ]]; then
  if [[ "${ENCRYPTED_STATUS}" != "enabled" ]]; then
    echo "ERROR: Refusing off-host replication without BACKUP_ENCRYPTION_KEY_FILE" >&2
    exit 1
  fi
  SSH_CMD="ssh -o BatchMode=yes -o StrictHostKeyChecking=accept-new"
  if [[ -n "${BACKUP_REMOTE_SSH_KEY}" ]]; then
    SSH_CMD="${SSH_CMD} -i ${BACKUP_REMOTE_SSH_KEY}"
  fi
  echo "Replicating encrypted backups off-host to ${BACKUP_REMOTE_TARGET}..."
  rsync -az --chmod=F600 -e "${SSH_CMD}" \
    "${PG_DUMP_FILE}.enc" "${MINIO_ARCHIVE_FILE}.enc" "${BACKUP_REMOTE_TARGET}/"
  REMOTE_STATUS="replicated"
fi

if [[ -n "${BACKUP_RCLONE_REMOTE}" ]]; then
  if [[ "${ENCRYPTED_STATUS}" != "enabled" ]]; then
    echo "ERROR: Refusing rclone replication without BACKUP_ENCRYPTION_KEY_FILE" >&2
    exit 1
  fi
  command -v rclone >/dev/null 2>&1 || { echo "ERROR: rclone not installed" >&2; exit 1; }
  echo "Replicating encrypted backups to rclone remote ${BACKUP_RCLONE_REMOTE}..."
  for f in "${PG_DUMP_FILE}.enc" "${MINIO_ARCHIVE_FILE}.enc"; do
    rclone copyto --retries 3 "${f}" "${BACKUP_RCLONE_REMOTE}/$(basename "${f}")"
    local_size="$(stat -c %s "${f}")"
    remote_size="$(rclone size --json "${BACKUP_RCLONE_REMOTE}/$(basename "${f}")" | sed -n 's/.*"bytes":\([0-9]*\).*/\1/p')"
    if [[ "${local_size}" != "${remote_size}" ]]; then
      echo "ERROR: rclone size mismatch for $(basename "${f}") (local=${local_size} remote=${remote_size:-missing})" >&2
      exit 1
    fi
  done
  if [[ "${BACKUP_RCLONE_RETENTION_DAYS}" =~ ^[0-9]+$ ]] && [[ "${BACKUP_RCLONE_RETENTION_DAYS}" -gt 0 ]]; then
    rclone delete --min-age "${BACKUP_RCLONE_RETENTION_DAYS}d" \
      --include 'icpe_prod_pg_*.dump.enc' --include 'icpe_prod_minio_*.tar.gz.enc' \
      "${BACKUP_RCLONE_REMOTE}" || echo "WARN: rclone remote retention pruning failed" >&2
  fi
  if [[ "${REMOTE_STATUS}" == "replicated" ]]; then
    REMOTE_STATUS="replicated+rclone"
  else
    REMOTE_STATUS="rclone"
  fi
fi

if [[ "${REMOTE_STATUS}" == "unconfigured" ]]; then
  echo "WARN: No off-host target configured; encrypted backups remain local only in ${BACKUP_DIR}." >&2
fi

if [[ "${RETENTION_DAYS}" =~ ^[0-9]+$ ]] && [[ "${RETENTION_DAYS}" -gt 0 ]]; then
  find "${BACKUP_DIR}" -maxdepth 1 -type f \
    \( -name 'icpe_prod_pg_*.dump' -o -name 'icpe_prod_pg_*.dump.enc' -o -name 'icpe_prod_minio_*.tar.gz' -o -name 'icpe_prod_minio_*.tar.gz.enc' \) \
    -mtime "+${RETENTION_DAYS}" -delete
fi

OK_TS="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
printf 'OK %s pg=%s minio=%s encrypted=%s remote=%s\n' \
  "${OK_TS}" "$(basename "${PG_DUMP_FILE}")" "$(basename "${MINIO_ARCHIVE_FILE}")" \
  "${ENCRYPTED_STATUS}" "${REMOTE_STATUS}" > "${STATUS_FILE}"
chmod 600 "${STATUS_FILE}"
logger -t icpe-prod-backup -p user.info "ICPE production backup OK (${OK_TS}, encrypted=${ENCRYPTED_STATUS}, remote=${REMOTE_STATUS})"

echo "Backup complete and verified: ${PG_DUMP_FILE} $(du -h "${PG_DUMP_FILE}" | awk '{print $1}'), ${MINIO_ARCHIVE_FILE} $(du -h "${MINIO_ARCHIVE_FILE}" | awk '{print $1}') (encrypted=${ENCRYPTED_STATUS}, remote=${REMOTE_STATUS})"

#!/usr/bin/env bash
set -euo pipefail

# Non-destructive ICPE Production backup script (PostgreSQL + MinIO).
# Validates pg_dump with `pg_restore --list` before applying retention pruning.

COMPOSE_FILE="${COMPOSE_FILE:-docker-compose.prod.yml}"
ENV_FILE="${ENV_FILE:-.env.prod}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/icpe-prod}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
MINIO_VOLUME="${MINIO_VOLUME:-icpe-prod_icpe_prod_minio_data}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"

if [[ ! -f "${ENV_FILE}" ]]; then
  echo "ERROR: ${ENV_FILE} not found." >&2
  exit 1
fi

_read_env_var() {
  local key="$1"
  local val
  val="$(grep -E "^${key}=" "${ENV_FILE}" | tail -n 1 | cut -d= -f2- || true)"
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

mkdir -p "${BACKUP_DIR}"
chmod 700 "${BACKUP_DIR}"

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

if [[ "${RETENTION_DAYS}" =~ ^[0-9]+$ ]] && [[ "${RETENTION_DAYS}" -gt 0 ]]; then
  find "${BACKUP_DIR}" -maxdepth 1 -type f \
    \( -name 'icpe_prod_pg_*.dump' -o -name 'icpe_prod_minio_*.tar.gz' \) \
    -mtime "+${RETENTION_DAYS}" -delete
fi

echo "Backup complete and verified: ${PG_DUMP_FILE} $(du -h "${PG_DUMP_FILE}" | awk '{print $1}'), ${MINIO_ARCHIVE_FILE} $(du -h "${MINIO_ARCHIVE_FILE}" | awk '{print $1}')"

#!/usr/bin/env bash
set -euo pipefail

# Non-destructive restore verification drill against an isolated temporary Postgres 17 container.
# Never touches the live production database or volumes.

DUMP_FILE="${1:?Usage: restore-drill.sh <path-to-pg-dump>}"
PG_USER="${POSTGRES_USER:-icpe_migrator}"
PG_DB="${POSTGRES_DB:-icpe_prod}"
DRILL_CONTAINER="icpe-restore-drill-$$"
DRILL_PASS="drill_$(date +%s)"

if [[ ! -s "${DUMP_FILE}" ]]; then
  echo "ERROR: Dump file missing or empty: ${DUMP_FILE}" >&2
  exit 1
fi

cleanup() {
  docker rm -f "${DRILL_CONTAINER}" >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "Starting isolated PostgreSQL 17 restore-drill container (${DRILL_CONTAINER})..."
docker run -d --name "${DRILL_CONTAINER}" \
  -e "POSTGRES_USER=${PG_USER}" \
  -e "POSTGRES_PASSWORD=${DRILL_PASS}" \
  -e "POSTGRES_DB=${PG_DB}" \
  postgres:17-alpine >/dev/null

READY_STREAK=0
for _ in $(seq 1 60); do
  if docker exec "${DRILL_CONTAINER}" psql -U "${PG_USER}" -d "${PG_DB}" -tAc "SELECT 1;" >/dev/null 2>&1; then
    READY_STREAK=$((READY_STREAK + 1))
    if [[ "${READY_STREAK}" -ge 2 ]]; then
      break
    fi
  else
    READY_STREAK=0
  fi
  sleep 1
done
if [[ "${READY_STREAK}" -lt 2 ]]; then
  echo "ERROR: Restore-drill PostgreSQL container did not become ready in time" >&2
  exit 1
fi

echo "Creating stub non-owner roles if absent and restoring dump..."
docker exec "${DRILL_CONTAINER}" psql -U "${PG_USER}" -d "${PG_DB}" -v ON_ERROR_STOP=1 -c \
  "DO \$\$ BEGIN
     IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
       CREATE ROLE icpe_app_runtime NOLOGIN;
     END IF;
     IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_auth_lookup') THEN
       CREATE ROLE icpe_auth_lookup NOLOGIN;
     END IF;
     IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_auth_login') THEN
       CREATE ROLE icpe_auth_login NOLOGIN;
     END IF;
     IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
       CREATE ROLE icpe_mcp_readonly NOLOGIN;
     END IF;
   END \$\$;" >/dev/null

docker exec -i "${DRILL_CONTAINER}" pg_restore -U "${PG_USER}" -d "${PG_DB}" --no-owner --no-privileges < "${DUMP_FILE}"

ALEMBIC_REV="$(docker exec "${DRILL_CONTAINER}" psql -U "${PG_USER}" -d "${PG_DB}" -tAc "SELECT version_num FROM alembic_version LIMIT 1;")"
TABLE_CNT="$(docker exec "${DRILL_CONTAINER}" psql -U "${PG_USER}" -d "${PG_DB}" -tAc "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'public';")"

echo "RESTORE_DRILL_PASS: alembic_version=${ALEMBIC_REV} public_tables=${TABLE_CNT}"

# ICPE Production Deployment & Update Runbook (`icpe-plesk`)

> **Current Production Topology:**
> - **Domain:** `https://icpe.pakzhi.com` (public IPv4-only DNS; TLS terminated by Plesk Nginx)
> - **Platform:** Plesk Obsidian + Docker Compose
> - **Project name:** `icpe-plesk`
> - **Compose directory:** `/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack`
> - **Compose file:** `docker-compose.plesk.yml`
> - **Environment file:** `.env` (outside `httpdocs/`, mode `0600` / minimal `psaadm` read access)
> - **Registry:** `ghcr.io` (immutable `sha-<40-char-sha>` tags, optional `@sha256:<digest>` pinning)
> - **Dedicated ICPE volumes:** `icpe-plesk_icpe_plesk_pg_data`, `icpe-plesk_icpe_plesk_redis_data`, `icpe-plesk_icpe_plesk_minio_data`, `icpe-plesk_icpe_plesk_internal_certs`
> - **Protected host MinIO (NEVER TOUCH):** `/var/lib/minio`
>
> **Legacy Topology Notice:** `docker-compose.prod.yml`, `.env.prod.example`, `deploy/prod/Caddyfile`, and references to `icpe-prod` / `icpe.pishrotak.ir` represent the **legacy Caddy deployment topology** and are retained only as historical reference. They are **not** the active production stack on Plesk.
>
> **Related runbooks:** [Release Process](release-process.md) · [Rollback Procedure](rollback-procedure.md) · [Plesk Deployment Details](plesk-production-deployment.md) · [Operator Auth CLI](operator-auth-cli.md)

---

## 1. Mandatory Product Owner Approval Gate

Do **not** execute any command that pulls images, modifies `.env`, runs migrations, or restarts containers until explicit written Product Owner approval is recorded per [Release Process §5](release-process.md#5-mandatory-product-owner-approval-gate).

**Permanent safety prohibitions:**
- Never run `docker compose down -v` or delete/prune ICPE named volumes.
- Never touch, mount, restart, or back up into `/var/lib/minio` (separate host MinIO service).
- Never deploy mutable image tags such as `latest`.
- Never disable TLS verification (`rediss://` and `MINIO_USE_SSL=true` are strictly enforced).
- Never print `.env` values or run `docker compose config` without `--quiet` in shared logs.

---

## 2. Redis Data & Queue Recovery Classification

| Store | Volume | Authoritative? | Contents & Recovery Classification |
| --- | --- | --- | --- |
| **PostgreSQL 17** | `icpe_plesk_pg_data` | **Yes (primary)** | All tenants, users, auth events, content, SEO, media metadata, workflow/sync job records |
| **ICPE MinIO** | `icpe_plesk_minio_data` | **Yes (media objects)** | Uploaded originals, derived media assets, object binaries in bucket `icpe-plesk-media` |
| **Redis 7 (TLS)** | `icpe_plesk_redis_data` | **No (cache & wake-up signals)** | AOF-persisted authz cache (TTL ≤ 30s), rate-limit counters, and ephemeral worker wake-up notifications (`wp_wakeup.py`). Authoritative job state lives in PostgreSQL; after Redis loss/restart, workers resume polling PostgreSQL automatically. No separate Redis restore is required beyond starting a healthy TLS Redis container. |
| **Internal TLS certs** | `icpe_plesk_internal_certs` | **Yes (internal PKI)** | Internal ECDSA CA (`internal-ca.{key,crt}`) and leaf certs for Redis and MinIO. Preserved by `tls-init` (regenerates only if missing/invalid). |

---

## 3. Pre-Deployment Checklist & Fail-Closed Backups

All commands below assume:

```bash
STACK_DIR="/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack"
BACKUP_DIR="/var/backups/icpe-plesk"
COMPOSE_ARGS=(-p icpe-plesk -f docker-compose.plesk.yml --env-file .env)
TS="$(date -u +%Y%m%dT%H%M%SZ)"
```

### 3.1 Verify Host & Stack State (Read-Only)

```bash
cd "$STACK_DIR"
docker compose "${COMPOSE_ARGS[@]}" ps -a
docker volume ls --format '{{.Name}}' | grep '^icpe-plesk_' | sort
# Record current image references (names/tags only — never print secrets)
grep -E '^(ICPE_BACKEND_IMAGE|ICPE_FRONTEND_IMAGE)=' .env
df -h "$STACK_DIR" "$BACKUP_DIR" 2>/dev/null || df -h "$STACK_DIR"
```

### 3.2 Fail-Closed PostgreSQL Backup

Writes to a temporary `.tmp` file, checks non-empty size, validates archive integrity with `pg_restore --list`, computes SHA-256, and atomically moves to the final path. Cleans up the temp file on failure.

```bash
set -euo pipefail
umask 077
mkdir -p "$BACKUP_DIR"

PG_TMP="${BACKUP_DIR}/icpe_prod_${TS}.dump.tmp"
PG_FINAL="${BACKUP_DIR}/icpe_prod_${TS}.dump"
PG_SHA="${PG_FINAL}.sha256"

cleanup_pg() { rm -f "$PG_TMP"; }
trap cleanup_pg EXIT

docker compose -p icpe-plesk -f "$STACK_DIR/docker-compose.plesk.yml" --env-file "$STACK_DIR/.env" \
  exec -T postgres pg_dump -U icpe_migrator -d icpe_prod -Fc > "$PG_TMP"

test -s "$PG_TMP"
pg_restore --list "$PG_TMP" >/dev/null
sha256sum "$PG_TMP" | sed "s|${PG_TMP}|${PG_FINAL}|" > "${PG_SHA}.tmp"
mv -f "$PG_TMP" "$PG_FINAL"
mv -f "${PG_SHA}.tmp" "$PG_SHA"
trap - EXIT
echo "PG_BACKUP_OK: $PG_FINAL"
```

### 3.3 Fail-Closed ICPE MinIO Volume Backup (`icpe_plesk_minio_data`)

Backs up **only** the dedicated Docker named volume `icpe-plesk_icpe_plesk_minio_data` (read-only mount `:ro`). **Never** mounts or reads `/var/lib/minio`.

```bash
set -euo pipefail
umask 077
mkdir -p "$BACKUP_DIR"

MINIO_VOL="icpe-plesk_icpe_plesk_minio_data"
# Hard guard: refuse to run if volume name does not match dedicated ICPE Plesk volume
[[ "$MINIO_VOL" == "icpe-plesk_icpe_plesk_minio_data" ]]
docker volume inspect "$MINIO_VOL" >/dev/null

MINIO_TMP="${BACKUP_DIR}/icpe_minio_${TS}.tar.gz.tmp"
MINIO_FINAL="${BACKUP_DIR}/icpe_minio_${TS}.tar.gz"
MINIO_SHA="${MINIO_FINAL}.sha256"

cleanup_minio() { rm -f "$MINIO_TMP"; }
trap cleanup_minio EXIT

docker run --rm --network none \
  -v "${MINIO_VOL}:/source:ro" \
  -v "${BACKUP_DIR}:/backup" \
  alpine:3.21 tar -C /source -czf "/backup/$(basename "$MINIO_TMP")" .

test -s "$MINIO_TMP"
tar -tzf "$MINIO_TMP" >/dev/null
sha256sum "$MINIO_TMP" | sed "s|${MINIO_TMP}|${MINIO_FINAL}|" > "${MINIO_SHA}.tmp"
mv -f "$MINIO_TMP" "$MINIO_FINAL"
mv -f "${MINIO_SHA}.tmp" "$MINIO_SHA"
trap - EXIT
echo "MINIO_BACKUP_OK: $MINIO_FINAL"
```

> **Note on `deploy/prod/backup.sh`:** The legacy script defaults to `icpe-prod` paths and volume `icpe-prod_icpe_prod_minio_data`. Do **not** run it with defaults on Plesk.

### 3.4 Restore Procedures (Only During Approved Recovery)

- **PostgreSQL restore:** See [Rollback Procedure §4](rollback-procedure.md#4-schema-changing-rollback--postgresql-restore).
- **ICPE MinIO volume restore:** See [Rollback Procedure §5](rollback-procedure.md#5-icpe-minio-volume-restore-icpe-plesk_icpe_plesk_minio_data).

---

## 4. Controlled Production Update Sequence

Execute only after Sections 1 and 3 pass:

```bash
set -euo pipefail
cd /var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack

# 1. Back up previous Compose file if Compose itself is changing (never overwrite .env blindly)
cp -p docker-compose.plesk.yml "docker-compose.plesk.yml.bak-$(date -u +%Y%m%dT%H%M%SZ)"

# 2. Update ONLY ICPE_BACKEND_IMAGE and ICPE_FRONTEND_IMAGE in .env to the approved immutable refs
#    (and replace docker-compose.plesk.yml if this release includes Compose changes)

# 3. Validate Compose syntax & interpolation silently (never prints secrets)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env config --quiet

# 4. Pull immutable images from GHCR
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env pull

# 5. Ensure internal TLS certs are valid (idempotent; preserves existing valid CA/leaves)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env run --rm --no-deps tls-init

# 6. Confirm dependencies (postgres, redis, minio) are running and healthy BEFORE migrate
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env ps postgres redis minio

# 7. Run migrate as an isolated one-shot container (--no-deps avoids stopping/recreating active services;
#    DO NOT use `up --abort-on-container-exit`, which stops attached production dependencies)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env run --rm --no-deps migrate

# 8. Roll application services only after migrate exits 0 (preserving all named volumes)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env up -d --no-deps \
  api frontend worker-wp-sync worker-wp-media-sync worker-media-process worker-media-retention
```

> **If `tls-init` rotated the CA or leaf certificates:** Restart `redis` and `minio` (`up -d --force-recreate --no-deps redis minio`) and confirm both are healthy before Step 7.
> **If `migrate` exits non-zero:** **STOP.** Do **not** restart `api` or workers, do **not** retry blindly, and proceed to failure triage / [Rollback Procedure](rollback-procedure.md).

---

## 5. Post-Deployment Verification (Read-Only Smoke Checks)

```bash
# Container health states (all 9 steady-state services running/healthy)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env ps -a

# Loopback-only direct backend & frontend checks
curl -fsS http://127.0.0.1:18000/api/v1/health/ready
curl -sS -o /dev/null -w "frontend_loopback=%{http_code}\n" http://127.0.0.1:13000/

# Public HTTPS checks (verifies Plesk Nginx `location ^~ /api/` precedence)
curl -fsS -i https://icpe.pakzhi.com/api/v1/health/ready
curl -sS -o /dev/null -w "auth_me=%{http_code} %{content_type}\n" https://icpe.pakzhi.com/api/v1/auth/me
curl -sS -o /dev/null -w "frontend_public=%{http_code} %{content_type}\n" https://icpe.pakzhi.com/
curl -sS -X POST -o /dev/null -w "auth_refresh=%{http_code} %{content_type}\n" https://icpe.pakzhi.com/api/v1/auth/refresh

# Confirm zero unexpected public ports
ss -tlnp | grep -E ':(13000|18000)\b'
```

Expected results:
- `/api/v1/health/ready` → HTTP `200` JSON (`"status":"ok"`, `"database":"ok"`, `"redis":"ok"`).
- `/api/v1/auth/me` (unauthenticated) → HTTP `401` JSON (never frontend `404` HTML).
- `/` → HTTP `200` HTML.
- `13000` and `18000` bound **only** to `127.0.0.1`.

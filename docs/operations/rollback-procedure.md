# ICPE Production Rollback Procedure (`icpe-plesk`)

> **Production Stack:** `icpe-plesk` at `/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack` (`docker-compose.plesk.yml` + `.env`)
> **Domain:** `https://icpe.pakzhi.com`
> **Protected Host MinIO (NEVER TOUCH):** `/var/lib/minio`
> **Related runbooks:** [Release Process](release-process.md) · [Production Deployment](production-deployment.md)

---

## 1. Golden Rules

1. **Never** run `docker compose down -v`.
2. **Never** delete, recreate, or prune ICPE named volumes (`icpe_plesk_pg_data`, `icpe_plesk_redis_data`, `icpe_plesk_minio_data`, `icpe_plesk_internal_certs`).
3. **Never** assume live Docker volume names — verify exact names via [Production Deployment §3.1](production-deployment.md#31-read-only-live-docker-volume-identity-verification-required-first) before any restore.
4. **Never** assume an Alembic database migration is reversible or that older application code is compatible with a newer schema.
5. **Never** touch `/var/lib/minio` (the host's unrelated MinIO installation).
6. **Always** verify backup SHA-256 checksums before restoring anything.
7. Obtain explicit Product Owner confirmation before executing any **schema-changing rollback or database/MinIO restore**.

---

## 2. Decision Tree: App-Only vs. Schema-Changing Rollback

| Situation | Use |
| --- | --- |
| Release had **no** new Alembic migrations and DB schema is unchanged | **§3 Application-Only Rollback** (fast, zero data loss, preserves TLS material) |
| Release applied new Alembic migration(s), **or** `migrate` failed mid-way | **§4 Schema-Changing Rollback** (stop app, assess forward-fix vs. full `pg_restore` from verified pre-deploy backup) |
| Corrupted/missing media objects in ICPE MinIO volume (`icpe_plesk_minio_data`) | **§5 ICPE MinIO Volume Restore** |
| Redis cache/connection issue only | **§6 Redis Recovery** (non-authoritative store) |

---

## 3. Application-Only Rollback (No Schema Changes)

Use **only** when the database schema is unchanged and compatible with the previous known-good immutable image SHA/digest. **Do not run `tls-init`** during an app-only rollback; existing TLS material is preserved.

```bash
set -euo pipefail
cd /var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack

# 1. Restore previous known-good immutable refs in .env:
#    ICPE_BACKEND_IMAGE=ghcr.io/seoprime90/icpe-backend:sha-<PREVIOUS_GOOD_SHA>
#    ICPE_FRONTEND_IMAGE=ghcr.io/seoprime90/icpe-frontend:sha-<PREVIOUS_GOOD_SHA>
#    (and restore docker-compose.plesk.yml.bak-* if Compose was changed)

# 2. Validate Compose silently (never prints secrets)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env config --quiet

# 3. Pull required previous images for EVERY service that will be recreated
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env pull \
  api frontend worker-wp-sync worker-wp-media-sync worker-media-process worker-media-retention

# 4. Recreate ALL application services on the previous images
#    (preserves postgres, redis, minio, internal TLS certs & all named volumes)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env up -d --no-deps \
  api frontend worker-wp-sync worker-wp-media-sync worker-media-process worker-media-retention

# 5. Run full post-rollback verification (§7)
```

---

## 4. Schema-Changing Rollback / PostgreSQL Restore

**Do not blindly run `alembic downgrade`.** Many migrations drop/alter columns, RLS policies, or role grants in ways that cannot be reversed safely without data loss.

### Option A — Forward Fix (preferred when schema is valid and data was written)
Keep the new schema, deploy a hotfix image built from a forward-fix commit on `main`, and verify health.

### Option B — Full Restore from Pre-Deploy Verified Backup (last resort; requires PO approval)

> **Warning:** Restoring a backup discards all database writes made after the backup timestamp. Confirm the PostgreSQL backup procedure has been tested in an isolated environment before relying on it for emergency recovery.

```bash
set -euo pipefail
cd /var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack

BACKUP_FILE="/var/backups/icpe-plesk/icpe_prod_<TIMESTAMP>.dump"
SHA_FILE="${BACKUP_FILE}.sha256"

# 1. Verify backup integrity BEFORE stopping services
test -s "$BACKUP_FILE"
sha256sum -c "$SHA_FILE"
pg_restore --list "$BACKUP_FILE" >/dev/null

# 2. Stop writers so no new DB transactions occur (postgres stays UP; volumes preserved)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env stop \
  frontend api worker-wp-sync worker-wp-media-sync worker-media-process worker-media-retention

# 3. Restore PostgreSQL dump
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env \
  exec -T postgres pg_restore -U icpe_migrator -d icpe_prod --clean --if-exists --no-owner --exit-on-error < "$BACKUP_FILE"

# 4. Roll .env images back to the matching previous known-good SHA/digest, validate, and pull ALL app services
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env config --quiet
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env pull \
  api frontend worker-wp-sync worker-wp-media-sync worker-media-process worker-media-retention

# 5. Start application services (do NOT run newer `migrate` against the restored older schema)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env up -d --no-deps \
  api frontend worker-wp-sync worker-wp-media-sync worker-media-process worker-media-retention

# 6. Run full post-rollback verification (§7)
```

---

## 5. ICPE MinIO Volume Restore (Verified Volume Only)

**Never** rely on a hard-coded volume name. Set `VERIFIED_MINIO_VOL` from the live read-only inspection in [Production Deployment §3.1](production-deployment.md#31-read-only-live-docker-volume-identity-verification-required-first). **Never** mount or modify `/var/lib/minio`.

```bash
set -euo pipefail
cd /var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack

MINIO_BACKUP="/var/backups/icpe-plesk/icpe_minio_<TIMESTAMP>.tar.gz"
MINIO_SHA="${MINIO_BACKUP}.sha256"
VERIFIED_MINIO_VOL="${VERIFIED_MINIO_VOL:?Set VERIFIED_MINIO_VOL from Production Deployment section 3.1}"

# Verify live volume identity & archive integrity BEFORE stopping services
VOL_PROJECT="$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$VERIFIED_MINIO_VOL")"
VOL_KEY="$(docker volume inspect --format '{{index .Labels "com.docker.compose.volume"}}' "$VERIFIED_MINIO_VOL")"
VOL_MOUNT="$(docker volume inspect --format '{{.Mountpoint}}' "$VERIFIED_MINIO_VOL")"
[[ "$VOL_PROJECT" == "icpe-plesk" ]] || { echo "ABORT: unexpected project label: $VOL_PROJECT"; exit 1; }
[[ "$VOL_KEY" == "icpe_plesk_minio_data" ]] || { echo "ABORT: unexpected volume key: $VOL_KEY"; exit 1; }
[[ "$VOL_MOUNT" != "/var/lib/minio"* ]] || { echo "ABORT: refusing host MinIO path"; exit 1; }

test -s "$MINIO_BACKUP"
sha256sum -c "$MINIO_SHA"
tar -tzf "$MINIO_BACKUP" >/dev/null

# Stop MinIO and media consumers
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env stop \
  minio api worker-media-process worker-media-retention

# Restore archive into the verified ICPE MinIO volume
docker run --rm --network none \
  -v "${VERIFIED_MINIO_VOL}:/target" \
  -v "$(dirname "$MINIO_BACKUP"):/backup:ro" \
  alpine:3.21 sh -c "rm -rf /target/* /target/.[!.]* /target/..?* && tar -C /target -xzf /backup/$(basename "$MINIO_BACKUP")"

# Restart MinIO, confirm HTTPS readiness (§7), then restart consumers
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env up -d --no-deps minio
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env up -d --no-deps \
  api worker-media-process worker-media-retention
```

---

## 6. Redis Recovery (Non-Authoritative Cache / Wake-Up Signals)

Redis (`icpe_plesk_redis_data`) stores only short-lived authz cache (≤ 30s TTL), rate-limit counters, and ephemeral worker wake-up notifications. Authoritative state lives in PostgreSQL.

```bash
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env restart redis
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env \
  exec -T redis redis-cli --tls --cacert /certs/redis/internal-ca.crt ping
```

---

## 7. Post-Rollback Verification (Explicit Checks)

Run the full readiness check suite from [Production Deployment §6](production-deployment.md#6-explicit-readiness-verification-do-not-rely-on-running-status-alone):

- PostgreSQL: `pg_isready` → `accepting connections`.
- Redis TLS: `redis-cli --tls --cacert /certs/redis/internal-ca.crt ping` → `PONG`.
- MinIO HTTPS (no Compose healthcheck exists): `https://minio:9000/minio/health/ready` strict CA check → `200`.
- All 4 workers: `http://127.0.0.1:8081/readyz` → `200`.
- Backend loopback + public HTTPS `/api/v1/health/ready` → HTTP `200` JSON (`database: "ok"`, `redis: "ok"`).
- Public `/api/v1/auth/me` (unauthenticated) → HTTP `401` JSON (not frontend `404` HTML).
- Public `POST /api/v1/auth/refresh` (no cookie) → auth error JSON (not frontend `404` HTML).
- Public `/` → HTTP `200` HTML.
- Incident timestamp, rollback SHA, backup file used, and root cause recorded in the operations log.

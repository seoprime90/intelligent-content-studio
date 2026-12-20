# ICPE Production Rollback Procedure (`icpe-plesk`)

> **Production Stack:** `icpe-plesk` at `/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack` (`docker-compose.plesk.yml` + `.env`)
> **Domain:** `https://icpe.pakzhi.com`
> **Protected Host MinIO (NEVER TOUCH):** `/var/lib/minio`
> **Related runbooks:** [Release Process](release-process.md) · [Production Deployment](production-deployment.md)

---

## 1. Golden Rules

1. **Never** run `docker compose down -v`.
2. **Never** delete, recreate, or prune `icpe-plesk_icpe_plesk_pg_data`, `icpe-plesk_icpe_plesk_redis_data`, `icpe-plesk_icpe_plesk_minio_data`, or `icpe-plesk_icpe_plesk_internal_certs`.
3. **Never** assume an Alembic database migration is reversible or that older application code is compatible with a newer schema.
4. **Never** touch `/var/lib/minio` (the host's unrelated MinIO installation).
5. **Always** verify backup SHA-256 checksums before restoring anything.
6. Obtain explicit Product Owner confirmation before executing any **schema-changing rollback or database restore**.

---

## 2. Decision Tree: App-Only vs. Schema-Changing Rollback

| Situation | Use |
| --- | --- |
| Release had **no** new Alembic migrations and DB schema is unchanged | **§3 Application-Only Rollback** (fast, zero data loss) |
| Release applied new Alembic migration(s), **or** `migrate` failed mid-way | **§4 Schema-Changing Rollback** (stop app, assess forward-fix vs. full `pg_restore` from pre-deploy verified backup) |
| Corrupted/missing media objects in `icpe-plesk_icpe_plesk_minio_data` | **§5 ICPE MinIO Volume Restore** |
| Redis cache/connection issue only | **§6 Redis Recovery** (non-authoritative store) |

---

## 3. Application-Only Rollback (No Schema Changes)

Use **only** when the database schema is unchanged and compatible with the previous known-good immutable image SHA/digest.

```bash
set -euo pipefail
cd /var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack

# 1. Restore previous known-good immutable refs in .env:
#    ICPE_BACKEND_IMAGE=ghcr.io/seoprime90/icpe-backend:sha-<PREVIOUS_GOOD_SHA>
#    ICPE_FRONTEND_IMAGE=ghcr.io/seoprime90/icpe-frontend:sha-<PREVIOUS_GOOD_SHA>
#    (and restore docker-compose.plesk.yml.bak-* if Compose was changed)

# 2. Validate Compose silently (never prints secrets)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env config --quiet

# 3. Pull previous images if not cached locally
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env pull api frontend

# 4. Recreate ONLY application services (preserves postgres, redis, minio & all volumes)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env up -d --no-deps \
  api frontend worker-wp-sync worker-wp-media-sync worker-media-process worker-media-retention

# 5. Run post-rollback smoke checks (§7)
```

---

## 4. Schema-Changing Rollback / PostgreSQL Restore

**Do not blindly run `alembic downgrade`.** Many migrations drop/alter columns, RLS policies, or role grants in ways that cannot be reversed safely without data loss.

Prefer one of two approved paths:

### Option A — Forward Fix (preferred when schema is valid and data was written)
Keep the new schema, deploy a hotfix image built from a forward-fix commit on `main`, and verify health.

### Option B — Full Restore from Pre-Deploy Verified Backup (last resort; requires PO approval)

> **Warning:** Restoring a backup discards all database writes made after the backup timestamp.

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

# 3. Restore PostgreSQL dump (clean existing objects and recreate schema atomically per object)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env \
  exec -T postgres pg_restore -U icpe_migrator -d icpe_prod --clean --if-exists --no-owner --exit-on-error < "$BACKUP_FILE"

# 4. Roll .env images back to the matching previous known-good SHA/digest & validate
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env config --quiet

# 5. Start application services (do NOT run newer `migrate` against the restored older schema)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env up -d --no-deps \
  api frontend worker-wp-sync worker-wp-media-sync worker-media-process worker-media-retention

# 6. Run post-rollback smoke checks (§7)
```

---

## 5. ICPE MinIO Volume Restore (`icpe-plesk_icpe_plesk_minio_data`)

Operates **exclusively** on `icpe-plesk_icpe_plesk_minio_data`. **Never** mounts or modifies `/var/lib/minio`.

```bash
set -euo pipefail
cd /var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack

MINIO_BACKUP="/var/backups/icpe-plesk/icpe_minio_<TIMESTAMP>.tar.gz"
MINIO_SHA="${MINIO_BACKUP}.sha256"
MINIO_VOL="icpe-plesk_icpe_plesk_minio_data"

# Hard guard + archive integrity check
[[ "$MINIO_VOL" == "icpe-plesk_icpe_plesk_minio_data" ]]
test -s "$MINIO_BACKUP"
sha256sum -c "$MINIO_SHA"
tar -tzf "$MINIO_BACKUP" >/dev/null

# Stop MinIO and media consumers
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env stop \
  minio api worker-media-process worker-media-retention

# Restore archive into dedicated ICPE MinIO volume
docker run --rm --network none \
  -v "${MINIO_VOL}:/target" \
  -v "$(dirname "$MINIO_BACKUP"):/backup:ro" \
  alpine:3.21 sh -c "rm -rf /target/* /target/.[!.]* /target/..?* && tar -C /target -xzf /backup/$(basename "$MINIO_BACKUP")"

# Restart MinIO, confirm TLS readiness, then restart consumers
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env up -d --no-deps minio
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env up -d --no-deps api worker-media-process worker-media-retention
```

---

## 6. Redis Recovery (Non-Authoritative Cache / Wake-Up Signals)

Redis (`icpe_plesk_redis_data`) stores only short-lived authz cache (≤ 30s TTL), rate-limit counters, and ephemeral worker wake-up notifications. Authoritative state lives in PostgreSQL.

```bash
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env restart redis
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env ps redis
```

---

## 7. Post-Rollback Verification

```bash
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env ps -a
curl -fsS https://icpe.pakzhi.com/api/v1/health/ready
curl -sS -o /dev/null -w "auth_me=%{http_code} %{content_type}\n" https://icpe.pakzhi.com/api/v1/auth/me
curl -sS -o /dev/null -w "frontend=%{http_code} %{content_type}\n" https://icpe.pakzhi.com/
```

Expected:
- All 9 steady-state services healthy/running.
- `/api/v1/health/ready` returns HTTP `200` JSON (`database: "ok"`, `redis: "ok"`).
- `/api/v1/auth/me` returns HTTP `401` JSON (not frontend HTML).
- `/` returns HTTP `200` HTML.
- Incident timestamp, rollback SHA, backup file used, and root cause recorded in the operations log.

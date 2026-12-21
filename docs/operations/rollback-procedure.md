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

# 1. Verify backup integrity inside postgres container (no host pg_restore required) BEFORE stopping services
test -s "$BACKUP_FILE"
sha256sum -c "$SHA_FILE"
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env \
  exec -T postgres pg_restore --list < "$BACKUP_FILE" >/dev/null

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

## 5. ICPE MinIO Volume Restore (Nonce-Isolated Fresh Volume — No `rm -rf`)

**Never** silently wipe an existing volume with `rm -rf`, **never** reuse a pre-existing volume (even if it already carries a matching drill label), and **never** extract directly into `icpe-plesk_icpe_plesk_minio_data` or any volume labeled `com.docker.compose.project=icpe-plesk`. This script acquires a local `flock` lock before preflight (held until cleanup exits), generates an unpredictable 128-bit `RUN_NONCE` inside the script, builds a unique volume name `icpe_minio_restore_${DRILL_ID}-${RUN_NONCE}`, refuses any pre-existing volume, creates the volume with `icpe.restore_run_nonce=${RUN_NONCE}`, and verifies ownership nonce, `Driver`, `Options` (no bind mounts), `Labels`, `Mountpoint`, and zero container attachments before extracting.

```bash
set -euo pipefail
cd /var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack

MINIO_BACKUP="/var/backups/icpe-plesk/icpe_minio_<TIMESTAMP>.tar.gz"
MINIO_SHA="${MINIO_BACKUP}.sha256"
DRILL_ID="${DRILL_ID:?Set DRILL_ID prefix for this isolated restore}"
LOCK_FILE="${LOCK_FILE:-/var/lock/icpe-restore-drill.lock}"

# 1. Acquire exclusive advisory lock BEFORE preflight (held on fd 9 until exit)
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
flock -n 9 || { echo "ABORT: another restore drill holds lock: $LOCK_FILE" >&2; exit 1; }

# 2. Validate DRILL_ID and generate unpredictable per-run 128-bit nonce
[[ "$DRILL_ID" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]{7,40}$ ]] || { echo "ABORT: invalid DRILL_ID format" >&2; exit 1; }
RUN_NONCE="$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')"
[[ "$RUN_NONCE" =~ ^[0-9a-f]{32}$ ]] || { echo "ABORT: failed to generate valid RUN_NONCE" >&2; exit 1; }

RESTORE_TARGET_VOL="icpe_minio_restore_${DRILL_ID}-${RUN_NONCE}"
case "$RESTORE_TARGET_VOL" in
  icpe-plesk_icpe_plesk_minio_data|icpe_plesk_minio_data|icpe-plesk_*|*pg_data*|*redis_data*|*internal_certs*)
    echo "ABORT: refusing production volume name: $RESTORE_TARGET_VOL" >&2
    exit 1
    ;;
esac

# 3. Refuse reuse: target volume MUST NOT already exist
if docker volume inspect "$RESTORE_TARGET_VOL" >/dev/null 2>&1; then
  echo "ABORT: target volume already exists; refusing to reuse: $RESTORE_TARGET_VOL" >&2
  exit 1
fi

# 4. Verify archive integrity BEFORE creating the volume
test -s "$MINIO_BACKUP"
sha256sum -c "$MINIO_SHA"
tar -tzf "$MINIO_BACKUP" >/dev/null

# 5. Create fresh isolated volume in THIS run tagged with RUN_NONCE
CREATED_NAME="$(docker volume create --driver local \
  --label "icpe.restore_drill_id=${DRILL_ID}" \
  --label "icpe.restore_run_nonce=${RUN_NONCE}" \
  "$RESTORE_TARGET_VOL")"
[[ "$CREATED_NAME" == "$RESTORE_TARGET_VOL" ]] || { echo "ABORT: unexpected created volume name: $CREATED_NAME" >&2; exit 1; }

# 6. Post-create ownership, label, driver, options (no bind mounts), mountpoint & attachment proof
TARGET_PROJECT="$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$RESTORE_TARGET_VOL")"
TARGET_DRILL_LABEL="$(docker volume inspect --format '{{index .Labels "icpe.restore_drill_id"}}' "$RESTORE_TARGET_VOL")"
TARGET_NONCE_LABEL="$(docker volume inspect --format '{{index .Labels "icpe.restore_run_nonce"}}' "$RESTORE_TARGET_VOL")"
TARGET_DRIVER="$(docker volume inspect --format '{{.Driver}}' "$RESTORE_TARGET_VOL")"
TARGET_OPTIONS="$(docker volume inspect --format '{{.Options}}' "$RESTORE_TARGET_VOL")"
TARGET_MOUNT="$(docker volume inspect --format '{{.Mountpoint}}' "$RESTORE_TARGET_VOL")"
ATTACHED_CONTAINERS="$(docker ps -a --filter "volume=${RESTORE_TARGET_VOL}" --format '{{.ID}}')"

[[ "$TARGET_PROJECT" != "icpe-plesk" ]] || { echo "ABORT: target volume belongs to production project icpe-plesk" >&2; exit 1; }
[[ "$TARGET_DRILL_LABEL" == "$DRILL_ID" ]] || { echo "ABORT: target volume missing matching icpe.restore_drill_id=${DRILL_ID}" >&2; exit 1; }
[[ "$TARGET_NONCE_LABEL" == "$RUN_NONCE" ]] || { echo "ABORT: target volume ownership nonce mismatch (possible race/reuse); manual inspection required" >&2; exit 1; }
[[ "$TARGET_DRIVER" == "local" ]] || { echo "ABORT: unexpected volume driver: $TARGET_DRIVER" >&2; exit 1; }
[[ -z "$TARGET_OPTIONS" || "$TARGET_OPTIONS" == "<no value>" || "$TARGET_OPTIONS" == "map[]" ]] || { echo "ABORT: unexpected volume driver options/bind mount: $TARGET_OPTIONS" >&2; exit 1; }
[[ -z "$ATTACHED_CONTAINERS" ]] || { echo "ABORT: target volume is already attached to container(s): $ATTACHED_CONTAINERS" >&2; exit 1; }
[[ -n "$TARGET_MOUNT" ]] || { echo "ABORT: empty target mountpoint" >&2; exit 1; }
[[ "$TARGET_MOUNT" != "/var/lib/minio"* ]] || { echo "ABORT: refusing host MinIO path" >&2; exit 1; }
[[ "$TARGET_MOUNT" != *"icpe-plesk_icpe_plesk_"* ]] || { echo "ABORT: refusing production volume mountpoint" >&2; exit 1; }
[[ -d "$TARGET_MOUNT" ]] || { echo "ABORT: target mountpoint missing: $TARGET_MOUNT" >&2; exit 1; }
[[ -z "$(ls -A "$TARGET_MOUNT")" ]] || { echo "ABORT: target volume is NOT empty; refusing to overwrite" >&2; exit 1; }

# 7. Extract using host GNU tar preserving numeric UID/GID, permissions, timestamps, xattrs & ACLs (no alpine:3.21)
tar --numeric-owner -p --xattrs --acls -C "$TARGET_MOUNT" -xzf "$MINIO_BACKUP"
echo "MINIO_RESTORE_INTO_FRESH_VOLUME_OK: $RESTORE_TARGET_VOL (nonce=$RUN_NONCE)"
```

> **Failure behavior:** If any post-create check or `tar` extraction fails, this script exits non-zero and **intentionally retains** `$RESTORE_TARGET_VOL` for manual inspection rather than silently deleting a potentially contested volume. Remove it only after verifying its `icpe.restore_run_nonce` label matches the failed run.

After verifying object integrity in the isolated restored volume (and obtaining explicit Product Owner approval for production cutover), switch the stack's MinIO volume binding to the verified volume and restart `minio`, `api`, `worker-media-process`, and `worker-media-retention`. See [Production Deployment §3.5](production-deployment.md#35-isolated-restore-drill-separate-from-production-recovery) for isolated drill steps.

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

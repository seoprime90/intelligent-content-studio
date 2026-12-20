# ICPE Production Deployment & Update Runbook (`icpe-plesk`)

> **Current Production Topology:**
> - **Domain:** `https://icpe.pakzhi.com` (public IPv4-only DNS; TLS terminated by Plesk Nginx)
> - **Platform:** Plesk Obsidian + Docker Compose
> - **Project name:** `icpe-plesk`
> - **Compose directory:** `/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack`
> - **Compose file:** `docker-compose.plesk.yml`
> - **Environment file:** `.env` (outside `httpdocs/`, mode `0600` / minimal `psaadm` read access)
> - **Registry:** `ghcr.io` (immutable `sha-<40-char-sha>` tags, optional `@sha256:<digest>` pinning)
> - **Logical Compose volume keys (`docker-compose.plesk.yml`):** `icpe_plesk_pg_data`, `icpe_plesk_redis_data`, `icpe_plesk_minio_data`, `icpe_plesk_internal_certs` (verify exact live Docker volume names per §3.1 — **never assume prefixes**)
> - **Protected host MinIO (NEVER TOUCH):** `/var/lib/minio`
>
> **Legacy Topology Notice:** `docker-compose.prod.yml`, `.env.prod.example`, `deploy/prod/Caddyfile`, and references to `icpe-prod` / `icpe.pishrotak.ir` represent the **legacy Caddy deployment topology** and are retained only as historical reference. They are **not** the active production stack on Plesk.
>
> **Related runbooks:** [Release Process](release-process.md) · [Rollback Procedure](rollback-procedure.md) · [Plesk Deployment Details](plesk-production-deployment.md) · [Operator Auth CLI](operator-auth-cli.md)

---

## 1. Mandatory Product Owner Approval Gate

Do **not** execute any command that pulls images, modifies `.env`, runs migrations, rotates TLS, or restarts containers until explicit written Product Owner approval is recorded per [Release Process §5](release-process.md#5-mandatory-product-owner-approval-gate).

**Permanent safety prohibitions:**
- Never run `docker compose down -v` or delete/prune ICPE named volumes.
- Never touch, mount, restart, or back up into `/var/lib/minio` (separate host MinIO service).
- Never deploy mutable image tags such as `latest`.
- Never disable TLS verification (`rediss://` and `MINIO_USE_SSL=true` are strictly enforced).
- Never print `.env` values or run `docker compose config` without `--quiet` in shared logs.
- Never authorize backup, restore, or volume operations based on hard-coded volume names without completing §3.1 live identity verification.

---

## 2. Storage, Redis & Queue Recovery Classification

| Store | Logical Volume Key | Authoritative? | Contents & Recovery Classification |
| --- | --- | --- | --- |
| **PostgreSQL 17** | `icpe_plesk_pg_data` | **Yes (primary)** | All tenants, users, auth events, content, SEO, media metadata, workflow/sync job records |
| **ICPE MinIO** | `icpe_plesk_minio_data` | **Yes (media objects)** | Uploaded originals, derived media assets, object binaries in bucket `icpe-plesk-media` |
| **Redis 7 (TLS)** | `icpe_plesk_redis_data` | **No (cache & wake-up signals)** | AOF-persisted authz cache (TTL ≤ 30s), rate-limit counters, and ephemeral worker wake-up notifications (`wp_wakeup.py`). Authoritative job state lives in PostgreSQL; after Redis loss/restart, workers resume polling PostgreSQL automatically. No separate Redis restore is required beyond starting a healthy TLS Redis container. |
| **Internal TLS certs** | `icpe_plesk_internal_certs` | **Yes (internal PKI)** | Internal ECDSA CA (`internal-ca.{key,crt}`) and leaf certs for Redis and MinIO. Preserved across ordinary app-only releases. |

---

## 3. Pre-Deployment Verification & Fail-Closed Backups

### 3.1 Read-Only Live Docker Volume Identity Verification (REQUIRED FIRST)

`docker-compose.plesk.yml` declares logical keys (`icpe_plesk_pg_data`, `icpe_plesk_redis_data`, `icpe_plesk_minio_data`, `icpe_plesk_internal_certs`). Actual live Docker volume names depend on the Compose project name and creation context (e.g., `icpe-plesk_<key>` or unprefixed `<key>` if created externally). **Never assume the name.**

```bash
set -euo pipefail
STACK_DIR="/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack"
cd "$STACK_DIR"

# 1. Inspect logical volume keys declared in Compose (safe; prints keys only, no secrets)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env config --volumes

# 2. List live Docker volumes matching icpe_plesk and inspect project label + mountpoint
docker volume ls --format '{{.Name}}' | grep 'icpe_plesk' | sort
docker volume ls --filter label=com.docker.compose.project=icpe-plesk \
  --format '{{.Name}}' | sort | xargs -r docker volume inspect \
  --format 'name={{.Name}} project={{index .Labels "com.docker.compose.project"}} volume={{index .Labels "com.docker.compose.volume"}} mountpoint={{.Mountpoint}}'

# 3. Record actual verified live volume names from the active containers (source of truth)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env ps -a --format '{{.Service}} {{.Name}}'
for svc in postgres redis minio; do
  echo "=== mounts for $svc ==="
  docker inspect "$(docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env ps -q "$svc")" \
    --format '{{range .Mounts}}type={{.Type}} name={{.Name}} source={{.Source}} dest={{.Destination}}{{"\n"}}{{end}}'
done
```

Verify before any backup or restore:
- Every volume's `com.docker.compose.project` label equals `icpe-plesk` and `com.docker.compose.volume` matches the expected logical key (`icpe_plesk_pg_data`, `icpe_plesk_redis_data`, `icpe_plesk_minio_data`, `icpe_plesk_internal_certs`).
- **No** container mount `source` points to `/var/lib/minio`.
- **Stop** if any volume is missing, ambiguous, or belongs to another project. Do **not** proceed with backup or restore until verified.

### 3.2 Record Current Images & Check Storage Capacity (Read-Only)

```bash
STACK_DIR="/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack"
BACKUP_DIR="/var/backups/icpe-plesk"
cd "$STACK_DIR"

# Record current image tags/digests (non-secret keys only)
grep -E '^(ICPE_BACKEND_IMAGE|ICPE_FRONTEND_IMAGE)=' .env
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env ps -a
df -h "$STACK_DIR" "$BACKUP_DIR" 2>/dev/null || df -h "$STACK_DIR"
```

### 3.3 Fail-Closed PostgreSQL Backup

Stages both dump and checksum inside a private temporary directory on the same filesystem (`mktemp -d`), registers cleanup immediately (preserving the original exit code and preventing recursive trap calls), refuses to overwrite existing artifacts via atomic hard-link publication (`ln`, which fails with non-zero if the target exists — unlike `mv -n`), cleans up only artifacts created by this execution if verification or publication fails, and verifies both `pg_restore --list` and `sha256sum -c` on the final files.

```bash
set -euo pipefail
umask 077

STACK_DIR="/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack"
BACKUP_DIR="/var/backups/icpe-plesk"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

PG_FINAL="${BACKUP_DIR}/icpe_prod_${TS}.dump"
PG_SHA="${PG_FINAL}.sha256"
[[ ! -e "$PG_FINAL" && ! -e "$PG_SHA" ]] || { echo "ABORT: backup file already exists" >&2; exit 1; }

WORK_DIR=""
PUBLISHED_FINAL=0
PUBLISHED_SHA=0
COMMITTED=0
IN_CLEANUP=0

cleanup_pg() {
  local rc=$?
  if [[ "$IN_CLEANUP" -eq 1 ]]; then
    exit "$rc"
  fi
  IN_CLEANUP=1
  trap - EXIT INT TERM

  if [[ "$COMMITTED" -ne 1 ]]; then
    [[ "$PUBLISHED_SHA" -eq 1 ]] && rm -f "$PG_SHA" || true
    [[ "$PUBLISHED_FINAL" -eq 1 ]] && rm -f "$PG_FINAL" || true
  fi
  if [[ -n "$WORK_DIR" && -d "$WORK_DIR" ]]; then
    rm -rf "$WORK_DIR" || true
  fi
  exit "$rc"
}
trap 'exit 130' INT
trap 'exit 143' TERM
trap cleanup_pg EXIT

WORK_DIR="$(mktemp -d "${BACKUP_DIR}/.pg_backup_${TS}.XXXXXX")"
PG_STAGE="${WORK_DIR}/icpe_prod_${TS}.dump"
SHA_STAGE="${WORK_DIR}/icpe_prod_${TS}.dump.sha256"

docker compose -p icpe-plesk -f "$STACK_DIR/docker-compose.plesk.yml" --env-file "$STACK_DIR/.env" \
  exec -T postgres pg_dump -U icpe_migrator -d icpe_prod -Fc > "$PG_STAGE"

test -s "$PG_STAGE"
pg_restore --list "$PG_STAGE" >/dev/null
sha256sum "$PG_STAGE" | sed "s|${PG_STAGE}|${PG_FINAL}|" > "$SHA_STAGE"
test -s "$SHA_STAGE"

# Atomic no-overwrite publish on same filesystem (`ln` fails non-zero if destination exists)
ln "$PG_STAGE" "$PG_FINAL"
PUBLISHED_FINAL=1
ln "$SHA_STAGE" "$PG_SHA"
PUBLISHED_SHA=1

# Verify published final artifacts before committing
pg_restore --list "$PG_FINAL" >/dev/null
sha256sum -c "$PG_SHA" >/dev/null

COMMITTED=1
echo "PG_BACKUP_OK: $PG_FINAL"
```

### 3.4 MinIO Backup Consistency & Fail-Closed Archive (`icpe_plesk_minio_data`)

> **Important consistency & availability warning:** A `tar` archive of a **live, actively written** MinIO data volume is **not** a verified application-consistent backup. Concurrent writes can cause torn metadata/object pairs.
>
> **Maintenance window impact:** This procedure temporarily stops `api`, `worker-media-process`, `worker-media-retention`, and `minio` to obtain a **quiescent filesystem archive**. During this window, the API, media uploads, and media reads are unavailable. It **must** be executed inside an approved maintenance window.
>
> **Recovery guarantee:** A non-recursive `EXIT`/`INT`/`TERM` trap is installed **before** stopping any service. It tracks whether stopping began (`SERVICES_STOPPED`), attempts recovery on every exit path (including archive failure or interruption), verifies that every stopped service returned to `running` state, never masks the original backup exit code, and alerts the operator if automatic recovery fails.
>
> **Do not claim the procedure is verified** until an isolated restore drill (restoring the archive into a disposable test volume and verifying object readability against a test MinIO instance) has been executed and recorded. No restore drill evidence is recorded in this repository yet.

Set `VERIFIED_MINIO_VOL` **only** to the exact volume name verified in §3.1 (`project=icpe-plesk`, `volume=icpe_plesk_minio_data`, mountpoint ≠ `/var/lib/minio`):

```bash
set -euo pipefail
umask 077

STACK_DIR="/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack"
BACKUP_DIR="/var/backups/icpe-plesk"
VERIFIED_MINIO_VOL="${VERIFIED_MINIO_VOL:?Set VERIFIED_MINIO_VOL from section 3.1 live inspection}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"
mkdir -p "$BACKUP_DIR"
chmod 700 "$BACKUP_DIR"

# Verify live volume metadata before stopping anything (hard-excludes /var/lib/minio)
VOL_PROJECT="$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$VERIFIED_MINIO_VOL")"
VOL_KEY="$(docker volume inspect --format '{{index .Labels "com.docker.compose.volume"}}' "$VERIFIED_MINIO_VOL")"
VOL_MOUNT="$(docker volume inspect --format '{{.Mountpoint}}' "$VERIFIED_MINIO_VOL")"
[[ "$VOL_PROJECT" == "icpe-plesk" ]] || { echo "ABORT: unexpected project label: $VOL_PROJECT" >&2; exit 1; }
[[ "$VOL_KEY" == "icpe_plesk_minio_data" ]] || { echo "ABORT: unexpected volume key: $VOL_KEY" >&2; exit 1; }
[[ "$VOL_MOUNT" != "/var/lib/minio"* ]] || { echo "ABORT: refusing host MinIO path" >&2; exit 1; }

MINIO_FINAL="${BACKUP_DIR}/icpe_minio_${TS}.tar.gz"
MINIO_SHA="${MINIO_FINAL}.sha256"
[[ ! -e "$MINIO_FINAL" && ! -e "$MINIO_SHA" ]] || { echo "ABORT: backup file already exists" >&2; exit 1; }

COMPOSE_ARGS=(-p icpe-plesk -f "$STACK_DIR/docker-compose.plesk.yml" --env-file "$STACK_DIR/.env")
STOP_SERVICES=(api worker-media-process worker-media-retention minio)
RECOVERY_SERVICES=(minio api worker-media-process worker-media-retention)

WORK_DIR=""
PUBLISHED_FINAL=0
PUBLISHED_SHA=0
COMMITTED=0
SERVICES_STOPPED=0
IN_CLEANUP=0

recover_services() {
  local recovery_ok=1
  if ! docker compose "${COMPOSE_ARGS[@]}" up -d --no-deps "${RECOVERY_SERVICES[@]}"; then
    echo "ERROR: SERVICE RECOVERY COMMAND FAILED — operator intervention required immediately!" >&2
    return 1
  fi
  local running
  running="$(docker compose "${COMPOSE_ARGS[@]}" ps --status running --services 2>/dev/null || true)"
  for svc in "${RECOVERY_SERVICES[@]}"; do
    if ! grep -Fxq "$svc" <<<"$running"; then
      echo "ERROR: SERVICE NOT RUNNING AFTER RECOVERY: $svc — operator intervention required!" >&2
      recovery_ok=0
    fi
  done
  if [[ "$recovery_ok" -ne 1 ]]; then
    return 1
  fi
  echo "SERVICE_RECOVERY_VERIFIED: ${RECOVERY_SERVICES[*]}"
  return 0
}

cleanup_minio() {
  local rc=$?
  if [[ "$IN_CLEANUP" -eq 1 ]]; then
    exit "$rc"
  fi
  IN_CLEANUP=1
  trap - EXIT INT TERM

  local final_rc=$rc
  if [[ "$SERVICES_STOPPED" -eq 1 ]]; then
    if recover_services; then
      SERVICES_STOPPED=0
    else
      if [[ "$final_rc" -eq 0 ]]; then
        final_rc=1
      fi
    fi
  fi

  if [[ "$COMMITTED" -ne 1 ]]; then
    [[ "$PUBLISHED_SHA" -eq 1 ]] && rm -f "$MINIO_SHA" || true
    [[ "$PUBLISHED_FINAL" -eq 1 ]] && rm -f "$MINIO_FINAL" || true
  fi
  if [[ -n "$WORK_DIR" && -d "$WORK_DIR" ]]; then
    rm -rf "$WORK_DIR" || true
  fi
  exit "$final_rc"
}
trap 'exit 130' INT
trap 'exit 143' TERM
trap cleanup_minio EXIT

WORK_DIR="$(mktemp -d "${BACKUP_DIR}/.minio_backup_${TS}.XXXXXX")"
MINIO_STAGE="${WORK_DIR}/icpe_minio_${TS}.tar.gz"
SHA_STAGE="${WORK_DIR}/icpe_minio_${TS}.tar.gz.sha256"

# Mark stopped BEFORE issuing stop so partial stops/interruptions still trigger recovery
SERVICES_STOPPED=1
docker compose "${COMPOSE_ARGS[@]}" stop "${STOP_SERVICES[@]}"

docker run --rm --network none \
  -v "${VERIFIED_MINIO_VOL}:/source:ro" \
  -v "${WORK_DIR}:/backup" \
  alpine:3.21 tar -C /source -czf "/backup/$(basename "$MINIO_STAGE")" .

# Recover and verify services before finalizing backup status
recover_services
SERVICES_STOPPED=0

test -s "$MINIO_STAGE"
tar -tzf "$MINIO_STAGE" >/dev/null
sha256sum "$MINIO_STAGE" | sed "s|${MINIO_STAGE}|${MINIO_FINAL}|" > "$SHA_STAGE"
test -s "$SHA_STAGE"

# Atomic no-overwrite publish on same filesystem (`ln` fails non-zero if destination exists)
ln "$MINIO_STAGE" "$MINIO_FINAL"
PUBLISHED_FINAL=1
ln "$SHA_STAGE" "$MINIO_SHA"
PUBLISHED_SHA=1

tar -tzf "$MINIO_FINAL" >/dev/null
sha256sum -c "$MINIO_SHA" >/dev/null

COMMITTED=1
echo "MINIO_QUIESCENT_ARCHIVE_OK: $MINIO_FINAL"
```

> **Note on `deploy/prod/backup.sh`:** The legacy script defaults to `icpe-prod` paths and volume `icpe-prod_icpe_prod_minio_data`. Do **not** run it with defaults on Plesk.

### 3.5 Restore Procedures & Isolated Restore Drill

- **PostgreSQL restore:** See [Rollback Procedure §4](rollback-procedure.md#4-schema-changing-rollback--postgresql-restore).
- **ICPE MinIO volume restore:** See [Rollback Procedure §5](rollback-procedure.md#5-icpe-minio-volume-restore-verified-volume-only).
- **Verification status:** Before relying on these backups for disaster recovery, execute an isolated restore drill into a temporary PostgreSQL database and disposable Docker volume (never targeting production volumes or `/var/lib/minio`) and record the date, checksum, row counts, and object count.

---

## 4. TLS Initialization Policy (Do NOT Run Automatically on App-Only Releases)

- **Ordinary app-only releases:** **Skip `tls-init`.** Existing valid CA and leaf certificates in `icpe_plesk_internal_certs` are preserved untouched.
- **When `tls-init` is required:** Initial stack creation, missing/corrupt/expired certificate, missing X.509 SKI/AKI extensions, or planned certificate rotation (**requires separate PO approval and maintenance window**).
- **Read-only detection of regeneration risk:** Record SHA-256 fingerprints of `/certs/internal-ca.crt`, `/certs/redis/redis.crt`, and `/certs/minio/public.crt` inside the cert volume before running `tls-init`, and compare afterwards.
- **If CA or any leaf certificate changed:** You **must** recreate `redis`, `minio`, `api`, and all 4 workers (`up -d --force-recreate --no-deps ...`) so no consumer retains stale TLS material, then verify all endpoints in §5 before running `migrate`.

---

## 5. Controlled Production Update Sequence

Execute only after §1 and §3 pass:

```bash
set -euo pipefail
cd /var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack

# 1. Back up previous Compose file if Compose itself is changing
cp -p docker-compose.plesk.yml "docker-compose.plesk.yml.bak-$(date -u +%Y%m%dT%H%M%SZ)"

# 2. Update ONLY ICPE_BACKEND_IMAGE and ICPE_FRONTEND_IMAGE in .env to the approved immutable refs
#    (and replace docker-compose.plesk.yml only if this release includes Compose changes)

# 3. Validate Compose syntax & interpolation silently (never prints secrets)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env config --quiet

# 4. Pull immutable images for ALL services that will be recreated
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env pull \
  api frontend worker-wp-sync worker-wp-media-sync worker-media-process worker-media-retention migrate

# 5. Confirm dependencies (postgres, redis, minio) are running and healthy BEFORE migrate
#    (Skip tls-init for ordinary app-only releases; see §4 if TLS changes are approved.)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env ps postgres redis minio

# 6. Run migrate as an isolated one-shot container ONLY when the release is schema-changing
#    or requires bootstrap verification (--no-deps avoids stopping active dependencies;
#    DO NOT use `up --abort-on-container-exit`, which stops attached production services)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env run --rm --no-deps migrate

# 7. Roll application services only after migrate exits 0 (preserving all named volumes)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env up -d --no-deps \
  api frontend worker-wp-sync worker-wp-media-sync worker-media-process worker-media-retention
```

> **If `migrate` exits non-zero:** **STOP.** Do **not** restart `api` or workers, do **not** retry blindly, and proceed to failure triage / [Rollback Procedure](rollback-procedure.md).

---

## 6. Explicit Readiness Verification (Do NOT Rely on `running` Status Alone)

`docker-compose.plesk.yml` does **not** define a Docker Compose `healthcheck` on `minio` (only `condition: service_started`). Therefore, `docker compose ps` alone cannot confirm full stack health. Run every independent check below:

```bash
set -euo pipefail
cd /var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack

# 1. Container states (reference only)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env ps -a

# 2. PostgreSQL readiness
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env \
  exec -T postgres pg_isready -U icpe_migrator -d icpe_prod

# 3. Redis TLS connectivity
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env \
  exec -T redis redis-cli --tls --cacert /certs/redis/internal-ca.crt ping

# 4. MinIO HTTPS readiness (strict TLS verification against internal CA; no Docker healthcheck exists)
docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env \
  exec -T api /app/backend/.venv/bin/python -c "
import ssl, urllib.request
ctx = ssl.create_default_context(cafile='/tmp/icpe-ca-bundle.crt')
ctx.check_hostname = True
ctx.verify_mode = ssl.CERT_REQUIRED
with urllib.request.urlopen('https://minio:9000/minio/health/ready', timeout=5, context=ctx) as r:
    assert r.status == 200, f'unexpected status: {r.status}'
print('MINIO_HTTPS_READY: 200')
"

# 5. All four worker /readyz endpoints
for w in worker-wp-sync worker-wp-media-sync worker-media-process worker-media-retention; do
  docker compose -p icpe-plesk -f docker-compose.plesk.yml --env-file .env \
    exec -T "$w" /app/backend/.venv/bin/python -c "
import urllib.request
with urllib.request.urlopen('http://127.0.0.1:8081/readyz', timeout=3) as r:
    assert 200 <= r.status < 300, f'unexpected status: {r.status}'
print('$w READY:', r.status)
"
done

# 6. Loopback-only direct API & Frontend checks
curl -fsS http://127.0.0.1:18000/api/v1/health/ready
curl -sS -o /dev/null -w "frontend_loopback=%{http_code}\n" http://127.0.0.1:13000/

# 7. Public HTTPS routing & auth smoke checks (verifies Plesk Nginx `location ^~ /api/`)
curl -fsS -i https://icpe.pakzhi.com/api/v1/health/ready
curl -sS -o /dev/null -w "auth_me=%{http_code} %{content_type}\n" https://icpe.pakzhi.com/api/v1/auth/me
curl -sS -o /dev/null -w "frontend_public=%{http_code} %{content_type}\n" https://icpe.pakzhi.com/
curl -sS -X POST -o /dev/null -w "auth_refresh=%{http_code} %{content_type}\n" https://icpe.pakzhi.com/api/v1/auth/refresh

# 8. Confirm loopback-only bindings
ss -tlnp | grep -E ':(13000|18000)\b'
```

Expected results:
- PostgreSQL → `accepting connections`.
- Redis TLS → `PONG`.
- MinIO HTTPS → `MINIO_HTTPS_READY: 200`.
- All 4 workers → `READY: 200`.
- `/api/v1/health/ready` → HTTP `200` JSON (`"status":"ok"`, `"database":"ok"`, `"redis":"ok"`).
- `/api/v1/auth/me` (unauthenticated) → HTTP `401` JSON (never frontend `404` HTML).
- `POST /api/v1/auth/refresh` (no cookie) → auth error JSON (never frontend `404` HTML).
- `/` → HTTP `200` HTML.
- `13000` and `18000` bound **only** to `127.0.0.1`.

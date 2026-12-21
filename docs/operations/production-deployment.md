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

### 3.2 Backup Destination, Permissions & Preflight Checks

**Proposed backup directory (not yet created on Production):** `/var/backups/icpe-plesk`
- Owner / Group: `root:root`
- Directory mode: `0700`
- Backup & checksum file mode: `0600` (enforced via `umask 077`)
- **Off-host backup status:** Not yet configured or verified (`rclone` is not installed; `rsync` is installed on the host). Do not invent remote storage destinations or credentials.

Run these read-only preflight checks before any approved backup (never prints `.env` or secrets):

```bash
set -euo pipefail
STACK_DIR="/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack"
BACKUP_DIR="/var/backups/icpe-plesk"
COMPOSE_FILE="${STACK_DIR}/docker-compose.plesk.yml"
cd "$STACK_DIR"

# 1. Verify Compose project & file quietly
[[ -f "$COMPOSE_FILE" && -f "${STACK_DIR}/.env" ]]
docker compose -p icpe-plesk -f "$COMPOSE_FILE" --env-file .env config --quiet

# 2. Required host tools (no host pg_dump/pg_restore/psql or alpine:3.21 required)
for tool in sha256sum tar gzip flock docker; do
  command -v "$tool" >/dev/null 2>&1 || { echo "ABORT: missing host tool: $tool" >&2; exit 1; }
done

# 3. Verify PostgreSQL client tools inside the postgres container (17.12 in Production)
docker compose -p icpe-plesk -f "$COMPOSE_FILE" --env-file .env \
  exec -T postgres sh -c 'pg_dump --version && pg_restore --version'

# 4. Record current image refs (non-secret keys only) & check disk/inodes
grep -E '^(ICPE_BACKEND_IMAGE|ICPE_FRONTEND_IMAGE)=' .env
df -h /var/backups "$STACK_DIR"
df -i /var/backups "$STACK_DIR"
if [[ -d "$BACKUP_DIR" ]]; then
  stat -c 'backup_dir mode=%a owner=%U:%G %n' "$BACKUP_DIR"
fi
```

### 3.3 Fail-Closed PostgreSQL Backup (Container PG 17.12 Tools Only)

The Production host has **no** host `pg_dump`, `pg_restore`, or `psql`. Both dump creation and `pg_restore --list` validation execute inside the `postgres` container (PG 17.12) via `docker compose exec -T postgres`. No shell pipelines hide `pg_dump` exit status.

Stages both dump and checksum inside a private temporary directory on the same filesystem (`mktemp -d`), registers cleanup immediately (preserving the original exit code and preventing recursive trap calls), refuses to overwrite existing artifacts via atomic hard-link publication (`ln`), cleans up only artifacts created by this execution if verification or publication fails, and verifies both `pg_restore --list` and `sha256sum -c` on the final files.

```bash
set -euo pipefail
umask 077

STACK_DIR="/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack"
BACKUP_DIR="/var/backups/icpe-plesk"
COMPOSE_FILE="${STACK_DIR}/docker-compose.plesk.yml"
COMPOSE_ARGS=(-p icpe-plesk -f "$COMPOSE_FILE" --env-file "$STACK_DIR/.env")
TS="$(date -u +%Y%m%dT%H%M%SZ)"

[[ -d "$BACKUP_DIR" ]] || { echo "ABORT: backup dir does not exist: $BACKUP_DIR" >&2; exit 1; }
[[ "$(stat -c '%a' "$BACKUP_DIR")" == "700" ]] || { echo "ABORT: backup dir must be mode 0700" >&2; exit 1; }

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

# Direct exec redirection preserves exact pg_dump exit status (no pipeline)
docker compose "${COMPOSE_ARGS[@]}" \
  exec -T postgres pg_dump -U icpe_migrator -d icpe_prod -Fc > "$PG_STAGE"

test -s "$PG_STAGE"
# Validate inside postgres container (no host pg_restore required)
docker compose "${COMPOSE_ARGS[@]}" \
  exec -T postgres pg_restore --list < "$PG_STAGE" >/dev/null

sha256sum "$PG_STAGE" | sed "s|${PG_STAGE}|${PG_FINAL}|" > "$SHA_STAGE"
test -s "$SHA_STAGE"

# Atomic no-overwrite publish on same filesystem (`ln` fails non-zero if destination exists)
ln "$PG_STAGE" "$PG_FINAL"
PUBLISHED_FINAL=1
ln "$SHA_STAGE" "$PG_SHA"
PUBLISHED_SHA=1

# Verify published final artifacts before committing
docker compose "${COMPOSE_ARGS[@]}" \
  exec -T postgres pg_restore --list < "$PG_FINAL" >/dev/null
sha256sum -c "$PG_SHA" >/dev/null

COMMITTED=1
echo "PG_BACKUP_OK: $PG_FINAL"
```

### 3.4 MinIO Backup Consistency & Fail-Closed Host Archive (`icpe_plesk_minio_data`)

> **No `alpine:3.21` dependency:** `alpine:3.21` is not installed on the Production host. This procedure archives the quiescent volume directly on the host using GNU `tar --numeric-owner -p --xattrs --acls` and `gzip` (via `tar -czf`, no shell pipeline masking `tar` exit status).
>
> **Important consistency & availability warning:** A `tar` archive of a **live, actively written** MinIO data volume is **not** a verified application-consistent backup. Concurrent writes can cause torn metadata/object pairs.
>
> **Maintenance window impact:** Temporarily stops `api`, `worker-media-process`, `worker-media-retention`, and `minio` to obtain a **quiescent filesystem archive**. During this window, the API, media uploads, and media reads are unavailable.
>
> **Metadata limitation:** If the target filesystem ever rejects `--xattrs` or `--acls`, fail closed and document the fallback (pinned local helper image or validated `mc mirror`) rather than silently dropping metadata.
>
> **Recovery guarantee:** A non-recursive `EXIT`/`INT`/`TERM` trap is installed **before** stopping any service. It tracks whether stopping began (`SERVICES_STOPPED`), attempts recovery on every exit path, verifies every stopped service returned to `running` state, never masks the original backup exit code, and emits an explicit operator alert if automatic recovery fails.

Set `VERIFIED_MINIO_VOL` **only** to the exact volume name verified in §3.1 (`project=icpe-plesk`, `volume=icpe_plesk_minio_data`, mountpoint ≠ `/var/lib/minio`):

```bash
set -euo pipefail
umask 077

STACK_DIR="/var/www/vhosts/pakzhi.com/icpe.pakzhi.com/icpe-stack"
BACKUP_DIR="/var/backups/icpe-plesk"
COMPOSE_FILE="${STACK_DIR}/docker-compose.plesk.yml"
COMPOSE_ARGS=(-p icpe-plesk -f "$COMPOSE_FILE" --env-file "$STACK_DIR/.env")
VERIFIED_MINIO_VOL="${VERIFIED_MINIO_VOL:?Set VERIFIED_MINIO_VOL from section 3.1 live inspection}"
TS="$(date -u +%Y%m%dT%H%M%SZ)"

[[ -d "$BACKUP_DIR" ]] || { echo "ABORT: backup dir does not exist: $BACKUP_DIR" >&2; exit 1; }
[[ "$(stat -c '%a' "$BACKUP_DIR")" == "700" ]] || { echo "ABORT: backup dir must be mode 0700" >&2; exit 1; }

# Verify live volume metadata before stopping anything (hard-excludes /var/lib/minio)
VOL_PROJECT="$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$VERIFIED_MINIO_VOL")"
VOL_KEY="$(docker volume inspect --format '{{index .Labels "com.docker.compose.volume"}}' "$VERIFIED_MINIO_VOL")"
VOL_MOUNT="$(docker volume inspect --format '{{.Mountpoint}}' "$VERIFIED_MINIO_VOL")"
[[ "$VOL_PROJECT" == "icpe-plesk" ]] || { echo "ABORT: unexpected project label: $VOL_PROJECT" >&2; exit 1; }
[[ "$VOL_KEY" == "icpe_plesk_minio_data" ]] || { echo "ABORT: unexpected volume key: $VOL_KEY" >&2; exit 1; }
[[ "$VOL_MOUNT" != "/var/lib/minio"* ]] || { echo "ABORT: refusing host MinIO path" >&2; exit 1; }
[[ -d "$VOL_MOUNT" ]] || { echo "ABORT: volume mountpoint not found: $VOL_MOUNT" >&2; exit 1; }

MINIO_FINAL="${BACKUP_DIR}/icpe_minio_${TS}.tar.gz"
MINIO_SHA="${MINIO_FINAL}.sha256"
[[ ! -e "$MINIO_FINAL" && ! -e "$MINIO_SHA" ]] || { echo "ABORT: backup file already exists" >&2; exit 1; }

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

# Host-side GNU tar preserving numeric UID/GID, permissions, timestamps, xattrs & ACLs (no alpine:3.21)
tar --numeric-owner -p --xattrs --acls -C "$VOL_MOUNT" -czf "$MINIO_STAGE" .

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

### 3.5 Isolated Restore Drill (Separate from Production Recovery)

Never run restore drills against `icpe_prod`, the production `postgres` container, or any volume/network belonging to Compose project `icpe-plesk`. **Do not assume `icpe_migrator` has `CREATE DATABASE` privilege**, and **never create or drop drill databases inside the production PostgreSQL instance**.

#### PostgreSQL Isolated Restore Drill (Disposable Container & Volume)

Acquires a local `flock` lock before preflight (held until cleanup completes), generates an unpredictable 128-bit `RUN_NONCE` inside the script, builds unique names `icpe_pg_drill_${DRILL_ID}-${RUN_NONCE}` and `icpe_pg_drill_db_${DRILL_ID}-${RUN_NONCE}`, verifies `Driver`, `Options`, `Labels`, `Mountpoint`, and zero attachments before `docker run --network none`, and performs **ownership-proven cleanup** (deletes a container or volume **only** when its live `icpe.restore_run_nonce` label equals this run's `$RUN_NONCE` — covering partial `docker run` failures without ever deleting foreign resources):

```bash
set -euo pipefail
umask 077

PG_BACKUP="${PG_BACKUP:?Set PG_BACKUP to verified /var/backups/icpe-plesk/icpe_prod_<TS>.dump}"
PG_SHA="${PG_BACKUP}.sha256"
DRILL_ID="${DRILL_ID:?Set DRILL_ID prefix for this isolated PG restore drill}"
LOCK_FILE="${LOCK_FILE:-/var/lock/icpe-restore-drill.lock}"

# 1. Acquire exclusive advisory lock BEFORE preflight (held on fd 9 until exit)
mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
flock -n 9 || { echo "ABORT: another restore drill holds lock: $LOCK_FILE" >&2; exit 1; }

# 2. Validate DRILL_ID and generate unpredictable per-run 128-bit nonce
[[ "$DRILL_ID" =~ ^[a-zA-Z0-9][a-zA-Z0-9_.-]{7,40}$ ]] || { echo "ABORT: invalid DRILL_ID format" >&2; exit 1; }
RUN_NONCE="$(head -c 16 /dev/urandom | od -An -tx1 | tr -d ' \n')"
[[ "$RUN_NONCE" =~ ^[0-9a-f]{32}$ ]] || { echo "ABORT: failed to generate valid RUN_NONCE" >&2; exit 1; }

DRILL_VOL="icpe_pg_drill_${DRILL_ID}-${RUN_NONCE}"
DRILL_CONTAINER="icpe_pg_drill_db_${DRILL_ID}-${RUN_NONCE}"

# 3. Verify backup integrity before creating any drill resource
test -s "$PG_BACKUP"
sha256sum -c "$PG_SHA" >/dev/null

# 4. Refuse reuse of any existing drill volume or container
if docker volume inspect "$DRILL_VOL" >/dev/null 2>&1; then
  echo "ABORT: drill volume already exists: $DRILL_VOL" >&2
  exit 1
fi
if docker container inspect "$DRILL_CONTAINER" >/dev/null 2>&1; then
  echo "ABORT: drill container already exists: $DRILL_CONTAINER" >&2
  exit 1
fi

IN_CLEANUP=0
cleanup_drill() {
  local rc=$?
  if [[ "$IN_CLEANUP" -eq 1 ]]; then exit "$rc"; fi
  IN_CLEANUP=1
  trap - EXIT INT TERM

  # Ownership-proven cleanup: handles partial `docker run` failures without deleting foreign resources
  if docker container inspect "$DRILL_CONTAINER" >/dev/null 2>&1; then
    local c_nonce
    c_nonce="$(docker container inspect --format '{{index .Config.Labels "icpe.restore_run_nonce"}}' "$DRILL_CONTAINER" 2>/dev/null || true)"
    if [[ "$c_nonce" == "$RUN_NONCE" ]]; then
      docker rm -f "$DRILL_CONTAINER" >/dev/null 2>&1 || echo "WARN: failed to remove owned drill container $DRILL_CONTAINER" >&2
    else
      echo "WARN: refusing to remove container $DRILL_CONTAINER (nonce mismatch; manual inspection required)" >&2
    fi
  fi

  if docker volume inspect "$DRILL_VOL" >/dev/null 2>&1; then
    local v_nonce
    v_nonce="$(docker volume inspect --format '{{index .Labels "icpe.restore_run_nonce"}}' "$DRILL_VOL" 2>/dev/null || true)"
    if [[ "$v_nonce" == "$RUN_NONCE" ]]; then
      docker volume rm "$DRILL_VOL" >/dev/null 2>&1 || echo "WARN: failed to remove owned drill volume $DRILL_VOL" >&2
    else
      echo "WARN: refusing to remove volume $DRILL_VOL (nonce mismatch; manual inspection required)" >&2
    fi
  fi

  exit "$rc"
}
trap 'exit 130' INT
trap 'exit 143' TERM
trap cleanup_drill EXIT

# 5. Create fresh isolated volume tagged with RUN_NONCE & verify ownership/driver/options/mountpoint/attachments
docker volume create --driver local \
  --label "icpe.restore_drill_id=${DRILL_ID}" \
  --label "icpe.restore_run_nonce=${RUN_NONCE}" \
  "$DRILL_VOL" >/dev/null

VOL_PROJECT="$(docker volume inspect --format '{{index .Labels "com.docker.compose.project"}}' "$DRILL_VOL")"
VOL_NONCE="$(docker volume inspect --format '{{index .Labels "icpe.restore_run_nonce"}}' "$DRILL_VOL")"
VOL_DRIVER="$(docker volume inspect --format '{{.Driver}}' "$DRILL_VOL")"
VOL_OPTIONS="$(docker volume inspect --format '{{.Options}}' "$DRILL_VOL")"
VOL_MOUNT="$(docker volume inspect --format '{{.Mountpoint}}' "$DRILL_VOL")"
ATTACHED_CONTAINERS="$(docker ps -a --filter "volume=${DRILL_VOL}" --format '{{.ID}}')"

[[ "$VOL_PROJECT" != "icpe-plesk" ]] || { echo "ABORT: drill volume belongs to icpe-plesk" >&2; exit 1; }
[[ "$VOL_NONCE" == "$RUN_NONCE" ]] || { echo "ABORT: drill volume ownership nonce mismatch (possible race/reuse)" >&2; exit 1; }
[[ "$VOL_DRIVER" == "local" ]] || { echo "ABORT: unexpected drill volume driver: $VOL_DRIVER" >&2; exit 1; }
[[ -z "$VOL_OPTIONS" || "$VOL_OPTIONS" == "<no value>" || "$VOL_OPTIONS" == "map[]" ]] || { echo "ABORT: unexpected drill volume options: $VOL_OPTIONS" >&2; exit 1; }
[[ -n "$VOL_MOUNT" && "$VOL_MOUNT" != "/var/lib/minio"* && "$VOL_MOUNT" != *"icpe-plesk_icpe_plesk_"* ]] || { echo "ABORT: unsafe drill volume mountpoint: $VOL_MOUNT" >&2; exit 1; }
[[ -z "$ATTACHED_CONTAINERS" ]] || { echo "ABORT: drill volume already attached to container(s): $ATTACHED_CONTAINERS" >&2; exit 1; }

# 6. Start disposable PostgreSQL 17 instance with --network none & throwaway credentials
DRILL_PG_PW="$(head -c 24 /dev/urandom | od -An -tx1 | tr -d ' \n')"
docker run -d --name "$DRILL_CONTAINER" --network none \
  --label "icpe.restore_drill_id=${DRILL_ID}" \
  --label "icpe.restore_run_nonce=${RUN_NONCE}" \
  -e POSTGRES_USER=drill_admin \
  -e POSTGRES_PASSWORD="$DRILL_PG_PW" \
  -e POSTGRES_DB=drill_restore \
  -v "${DRILL_VOL}:/var/lib/postgresql/data" \
  postgres:17-alpine >/dev/null

# 7. Wait for disposable PostgreSQL readiness (never connects to Production)
for i in $(seq 1 30); do
  if docker exec "$DRILL_CONTAINER" pg_isready -U drill_admin -d drill_restore >/dev/null 2>&1; then
    break
  fi
  sleep 1
done
docker exec "$DRILL_CONTAINER" pg_isready -U drill_admin -d drill_restore >/dev/null

# 8. Restore archive and verify row counts strictly inside the disposable container
docker exec -i "$DRILL_CONTAINER" pg_restore -U drill_admin -d drill_restore --no-owner --exit-on-error < "$PG_BACKUP"
docker exec "$DRILL_CONTAINER" psql -U drill_admin -d drill_restore -Atc \
  "SELECT 'tenants', COUNT(*) FROM tenants UNION ALL SELECT 'users', COUNT(*) FROM users;"
echo "PG_ISOLATED_DRILL_OK: $DRILL_ID (nonce=$RUN_NONCE)"
```

*(Note: line `POSTGRES_PASSWORD="$DRILL_PG_PW"` uses the disposable variable generated in-memory — never `.env` or production credentials. Automated tests validate this script with mocked `docker` commands; live execution against an isolated disposable container has not yet been performed.)*

#### MinIO Isolated Restore Drill

Use the fail-closed script in [Rollback Procedure §5](rollback-procedure.md#5-icpe-minio-volume-restore-nonce-isolated-fresh-volume--no-rm--rf), which creates `icpe_minio_restore_${DRILL_ID}-${RUN_NONCE}` itself during the run (aborting if it already exists), verifies `Driver`, `Options` (no bind mounts), `Labels` (including `icpe.restore_run_nonce`), `Mountpoint`, and zero container attachments, extracts the verified archive, and leaves all production volumes untouched. After verifying file/object counts, remove **only** `icpe_minio_restore_${DRILL_ID}-${RUN_NONCE}` (after confirming its `icpe.restore_run_nonce` label matches the drill run).

- **Production recovery** is documented separately in [Rollback Procedure](rollback-procedure.md) and requires explicit Product Owner approval.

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

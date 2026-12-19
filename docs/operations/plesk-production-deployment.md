# ICPE Plesk Production Deployment Runbook & Codex Review Brief

> **Status:** Prepared for independent review (Codex) and Product Owner approval. **Not deployed.**
> **Target:** Plesk Obsidian 18.0.83 / Debian 13 / Docker 29.10.2 / Docker Compose v5.8.1
> **Domain:** `https://icpe.pakzhi.com` (TLS managed by Plesk Nginx; public DNS is IPv4-only)
> **Source branch:** `deployment/plesk-production` (rebased onto `origin/main` @ `3ed3542763866936fccca3a56fa97ba78278377f`)

---

## 1. Architecture & Isolation

- **No Caddy / No public 80 or 443 bindings.** Plesk Nginx remains the sole owner of public ports `80` and `443` and TLS termination.
- **Zero host bind-mounts.** All runtime data and internal TLS certificates live in dedicated Docker named volumes, making `docker-compose.plesk.yml` fully compatible with Plesk Docker Compose GUI deployments.
- **Dedicated network:** `icpe_plesk_net` (default `172.30.0.0/24`, gateway `172.30.0.1`, configurable via `ICPE_PLESK_SUBNET`, `ICPE_PLESK_IP_RANGE`, `ICPE_PLESK_GATEWAY`).
- **Existing host MinIO untouched.** ICPE runs its own isolated MinIO instance, bucket (`icpe-plesk-media`), credentials, and volume (`icpe_plesk_minio_data`).
- **Unmodified production file.** `docker-compose.prod.yml` is completely untouched.

### Published Ports (Loopback-Only; IPv4 host bindings)

| Service | Host Binding | Container Port | Purpose |
| --- | --- | --- | --- |
| `api` | `127.0.0.1:18000` | `8000` | FastAPI backend for Plesk Nginx `/api/` proxy |
| `frontend` | `127.0.0.1:13000` | `3000` | TanStack Start / Nitro SSR frontend for Plesk Nginx `/` proxy |
| `postgres` | None | `5432` (internal) | PostgreSQL 17 |
| `redis` | None | `6379` (internal TLS) | Redis 7 (`rediss://`) |
| `minio` | None | `9000` (internal TLS), `9001` | Dedicated MinIO object storage |
| `worker-*` | None | `8081` (loopback inside container) | Background workers (`/readyz`) |

---

## 2. Files Added

| File | Purpose |
| --- | --- |
| `docker-compose.plesk.yml` | Self-contained Plesk Compose stack (`icpe-plesk`). |
| `.env.plesk.example` | Production environment variable template (no real secrets). |
| `docs/operations/plesk-production-deployment.md` | This runbook and Codex review brief. |

---

## 3. Container Images (Published and Pinned)

The following immutable images were successfully published by the release workflow for merge commit
`a075c2ac98a295026f7f9efc87713625e1ce99dc`:

- Backend: `ghcr.io/seoprime90/icpe-backend:sha-a075c2ac98a295026f7f9efc87713625e1ce99dc`
- Frontend: `ghcr.io/seoprime90/icpe-frontend:sha-a075c2ac98a295026f7f9efc87713625e1ce99dc`

Both GHCR packages are public; Plesk does not require a registry token for anonymous pulls.
The corresponding release workflow completed successfully. This confirms publication by CI;
it does not yet confirm a successful pull from the Plesk host.



- **`origin/main` SHA:** `3ed3542763866936fccca3a56fa97ba78278377f` (PR #95).
- **Previously supplied SHA:** `f5f6a76f1fda3f1bfd60a0a44884eff3c4bc2159` (PR #92). It **predates PR #85 (`da3d767`)** and PR #95 (`3ed3542`) and is missing GSC/SEO/RankMath fixes and hardening follow-ups in both backend and frontend. Do **not** assume `f5f6a76` is the final production release.
- **Unresolved blocker:** GHCR manifest existence for `sha-3ed3542763866936fccca3a56fa97ba78278377f` has not been verified from this sandbox (previous read-only checks on `c9e8503` returned `unauthorized` and anonymous token fetch failed).
- **How to verify from an internet-connected host (read-only):**
  ```bash
  docker manifest inspect ghcr.io/seoprime90/icpe-backend:sha-3ed3542763866936fccca3a56fa97ba78278377f
  docker manifest inspect ghcr.io/seoprime90/icpe-frontend:sha-3ed3542763866936fccca3a56fa97ba78278377f
  ```
- **If the `3ed3542` images do not yet exist in GHCR (requires separate PO approval to execute):**
  - Trigger `.github/workflows/release-images.yml` via GitHub Actions **`workflow_dispatch`** on branch `main` (or push a release tag `v*.*.*`).
  - Prerequisites: GitHub Actions enabled on `seoprime90/intelligent-content-studio`, `packages: write` permission (already defined in workflow), and `VITE_ICPE_API_URL=/api/v1` (already configured in workflow).
  - Do **not** build/push manually from a dirty local workstation.

---

### Public DNS and IPv4-only requirement

For `icpe.pakzhi.com`, configure an IPv4 `A` record pointing to the Plesk host's verified public IPv4 address.
Do not publish an `AAAA` record for this hostname. Do not disable IPv6 globally on the host or alter
Docker daemon networking. DNS A/AAAA policy controls the public hostname; it does not prove that
the host or Docker bridge has IPv6 disabled.

 (`tls-init`) — Zero Weakened Security

Because `backend/src/icpe/config.py` strictly enforces `rediss://` (`REDIS_URL`) and `MINIO_USE_SSL=true` when `ICPE_ENV=production`, TLS cannot be disabled.

`tls-init` runs once per stack startup using `${ICPE_BACKEND_IMAGE}` (already contains Python 3.13 + `cryptography`, requiring **no extra external image pull and no `apk add`**):

1. Writes to the dedicated named volume `icpe_plesk_internal_certs`.
2. **Idempotent:** If CA or leaf cert+key files already exist and are non-empty, they are preserved and **not** rotated on restart.
3. **Least-privilege permissions:**
   - `internal-ca.key`: `0600` (`0:0`) — unreadable by non-root runtime containers (`redis`, `minio`, `api`, `workers`).
   - `internal-ca.crt`: `0644`
   - `redis/redis.key`: `0600` (`999:999` — `redis:7-alpine` user)
   - `redis/redis.crt` & `redis/internal-ca.crt`: `0644`
   - `minio/private.key`: `0600` (`65532:65532` — **verified** from pinned `cgr.dev/chainguard/minio@sha256:a297e7c5e7f9f28dc7915cccf952f9a0acda26a1e22f667a502b1c751eee7096` image config: `User=65532`)
   - `minio/public.crt` & `minio/CAs/internal-ca.crt`: `0644`
4. Backend containers (`migrate`, `api`, workers) mount `icpe_plesk_internal_certs:/certs:ro`, append `/certs/internal-ca.crt` to `/etc/ssl/certs/ca-certificates.crt` into `/tmp/icpe-ca-bundle.crt`, and export `SSL_CERT_FILE=/tmp/icpe-ca-bundle.crt`.

### Certificate Expiration & Manual Rotation Procedure

- **Internal CA lifetime:** `3650` days (10 years). `tls-init` checks that both `internal-ca.key` and `internal-ca.crt` exist and are non-empty; it **never** silently regenerates or replaces a valid existing CA.
- **Leaf certificate lifetime (`redis`, `minio`):** Controlled by `INTERNAL_CERT_DAYS` (default `825` days). `tls-init` preserves existing non-empty leaf key/cert pairs across restarts.
- **Manual leaf rotation (zero CA change):**
  1. Confirm maintenance window and back up `icpe_plesk_internal_certs`.
  2. Remove **only** the leaf files (`redis/redis.{key,crt}` and/or `minio/{private.key,public.crt}`) inside `icpe_plesk_internal_certs` (do **not** delete `internal-ca.{key,crt}`).
  3. Re-run `tls-init` (it reuses the existing CA and issues fresh leaf certs with proper `0600` ownership).
  4. Restart `redis`, `minio`, `api`, and the 4 workers.
- **Manual CA rotation:** Requires a coordinated restart of **all** TLS-enabled services (`redis`, `minio`, `migrate`, `api`, workers) after replacing `internal-ca.{key,crt}` and leaf certs in a planned maintenance window.

---

## 5. Database Roles, Migration & Bootstrap Sequence

Three distinct PostgreSQL roles are preserved:

| Role | Env Var | Privileges |
| --- | --- | --- |
| `icpe_migrator` | `DATABASE_URL_MIGRATOR`, `DATABASE_URL_SYNC` | Schema owner used **only** by `postgres` init and `migrate` |
| `icpe_app_runtime` | `DATABASE_URL` | Non-owner, `NOBYPASSRLS`, used by `api` and workers |
| `icpe_auth_login` | `ICPE_AUTH_DATABASE_URL` | Non-owner, `NOBYPASSRLS`, inherits `icpe_auth_lookup`, used for auth |

**Startup sequence enforced by `depends_on`:**
1. `tls-init` completes (`service_completed_successfully`).
2. `postgres` becomes healthy (`pg_isready`), `redis` becomes healthy (`redis-cli --tls ping`), `minio` starts.
3. `migrate` builds `/tmp/icpe-ca-bundle.crt`, performs a bounded **HTTPS** readiness check against `https://minio:9000/minio/health/ready` (strict TLS verification against the combined CA bundle, `check_hostname=True`, `CERT_REQUIRED`, 3s request timeout, up to 30 attempts with 2s delay — fails closed with a clear error on deadline), then runs `uv run --no-sync alembic upgrade head`, then runs `uv run --no-sync python scripts/bootstrap_db.py --init-minio` (idempotently sets passwords/grants for `icpe_app_runtime` and `icpe_auth_login`, seeds `ai_capabilities`, and creates `MINIO_BUCKET`).
4. `api` (with **no** `DATABASE_URL_SYNC` / migrator credentials) and all 4 workers start only after `migrate` completes (`service_completed_successfully`).
5. `frontend` starts only after `api` is healthy (`/api/v1/health/ready`).

---

## 6. Persistent Volumes

| Volume Name | Mounted Path | Service(s) |
| --- | --- | --- |
| `icpe_plesk_pg_data` | `/var/lib/postgresql/data` | `postgres` |
| `icpe_plesk_redis_data` | `/data` | `redis` |
| `icpe_plesk_minio_data` | `/data` | `minio` |
| `icpe_plesk_internal_certs` | `/certs` (rw in `tls-init`, ro elsewhere) | `tls-init`, `redis`, `minio`, `migrate`, `api`, workers |

---

## 7. Required Environment Variables

All required variables are templated in `.env.plesk.example`:
- **Images:** `ICPE_BACKEND_IMAGE`, `ICPE_FRONTEND_IMAGE`
- **Origin & Network:** `ICPE_CORS_ORIGINS` (`https://icpe.pakzhi.com`), optional `ICPE_PLESK_SUBNET`, `ICPE_PLESK_IP_RANGE`, `ICPE_PLESK_GATEWAY`, optional `ICPE_PLESK_SUBNET`, `ICPE_PLESK_IP_RANGE`, `ICPE_PLESK_GATEWAY`
- **PostgreSQL:** `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `ICPE_APP_RUNTIME_PASSWORD`, `ICPE_AUTH_LOGIN_PASSWORD`, `DATABASE_URL`, `ICPE_AUTH_DATABASE_URL`, `DATABASE_URL_MIGRATOR`, `DATABASE_URL_SYNC`
- **Redis TLS:** `REDIS_PASSWORD`, `REDIS_URL` (`rediss://...`)
- **MinIO TLS:** `MINIO_ACCESS_KEY`, `MINIO_SECRET_KEY`, `MINIO_BUCKET`
- **Crypto / JWT:** `ICPE_CREDENTIAL_ENCRYPTION_KEY` (Fernet 32-byte URL-safe base64), `ICPE_JWT_ACTIVE_KID`, `ICPE_JWT_PRIVATE_KEY_PEM` (Ed25519), `ICPE_JWT_VERIFICATION_KEYS` (JSON map matching active key)
- **Optional AI:** `NINE_ROUTER_*`, `JEV_*`

Generate fresh secrets off-host (never reuse dev/staging credentials and never commit them):
- Passwords: `openssl rand -base64 24` (avoid URI-reserved chars like `@`, `:`, `/`, `?`, `#` inside DB/Redis URLs, or percent-encode them)
- Fernet key: `python3 -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
- Ed25519 keypair: use Python `cryptography` or `openssl genpkey -algorithm ED25519`

---

## 8. Plesk Nginx Directives (Domain-Only — Do NOT Edit Global Nginx)

In **Plesk → Domains → `icpe.pakzhi.com` → Apache & Nginx Settings → Additional nginx directives**:

```nginx
client_max_body_size 12m;

# API reverse proxy (covers /api/v1/* and any future /api/* endpoints)
location /api/ {
    proxy_pass http://127.0.0.1:18000;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
    proxy_read_timeout 60s;
    proxy_connect_timeout 10s;
}

# Frontend SSR reverse proxy (TanStack Start / Nitro node-server)
location / {
    proxy_pass http://127.0.0.1:13000;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 60s;
}
```

> Confirm in Plesk that **Proxy mode** is adjusted appropriately so Nginx handles `/` and `/api/` directly without Apache intercepting `/api/` routes.

---

## 9. Health Checks & Resource Limits

| Service | Health Check | CPU | RAM |
| --- | --- | --- | --- |
| `tls-init` | One-shot exit 0 | 0.25 | 128m |
| `postgres` | `pg_isready` (5s/3s/12) | 1.0 | 1024m |
| `redis` | `redis-cli --tls --cacert ... ping` (5s/3s/10) | 0.25 | 256m |
| `minio` | HTTPS readiness check (`https://minio:9000/minio/health/ready`) in `migrate` with strict CA verification | 0.5 | 512m |
| `migrate` | One-shot exit 0 | 0.5 | 384m |
| `api` | `GET http://127.0.0.1:8000/api/v1/health/ready` (15s/5s/6) | 1.5 | 1024m |
| `frontend` | `GET http://127.0.0.1:3000/` status < 500 (15s/5s/5) | 0.5 | 512m |
| `worker-wp-sync` | `GET http://127.0.0.1:8081/readyz` (15s/10s/5) | 0.5 | 384m |
| `worker-wp-media-sync` | `GET http://127.0.0.1:8081/readyz` (15s/10s/5) | 0.5 | 384m |
| `worker-media-process` | `GET http://127.0.0.1:8081/readyz` (15s/10s/5) | 1.0 | 768m |
| `worker-media-retention` | `GET http://127.0.0.1:8081/readyz` (15s/10s/5) | 0.25 | 256m |

Total ceiling: **~6.75 vCPU / ~5.2 GiB RAM** (excluding one-shot init/migrate once exited: **~6.0 vCPU / ~4.7 GiB RAM**).

---

## 10. Security Considerations

- **No weakened auth or TLS:** `ICPE_ENV=production`, `ICPE_AUTH_MODE=bearer_jwt`, Ed25519 JWT, Fernet Vault, `rediss://`, `MINIO_USE_SSL=true`.
- **Loopback-only exposure:** Only `127.0.0.1:13000` and `127.0.0.1:18000` are published.
- **No secrets in Compose or Git:** All secrets injected via Plesk environment variables (`:?` required checks fail fast if missing).
- **Proxy header trust:** `uvicorn` trusts only `${ICPE_PLESK_GATEWAY:-172.30.0.1}` for `--forwarded-allow-ips`.
- **MinIO console (`9001`)** is **not** published to the host.
- **CA private key (`internal-ca.key`)** is `0600` owned by `0:0`, preventing non-root runtime services from signing certificates.
- **`CP07_WORKFLOWS_ENABLED`** remains `"false"`.

---

## 11. Rollback Procedure

1. **Application rollback (image tag):** Update `ICPE_BACKEND_IMAGE` and `ICPE_FRONTEND_IMAGE` in Plesk Docker Compose to the previous known-good immutable SHA and redeploy the stack. Do **not** delete named volumes.
2. **Nginx rollback:** Remove the added directives from `icpe.pakzhi.com` → Apache & Nginx Settings and restore the previous domain setting.
3. **Full stack stop (data-preserving):** Stop/remove containers for project `icpe-plesk` in Plesk GUI **without** deleting volumes `icpe_plesk_pg_data`, `icpe_plesk_redis_data`, `icpe_plesk_minio_data`, or `icpe_plesk_internal_certs`.
4. **Database rollback:** Always take a `pg_dump` backup of `icpe_prod` before running upgrades involving new Alembic migrations. Never run destructive `alembic downgrade` in production without a verified backup.

---

## 12. Known Limitations & Unresolved Blockers

1. **GHCR image existence for `3ed3542763866936fccca3a56fa97ba78278377f` unverified** from this sandbox (GHCR token endpoint unreachable / `unauthorized` on prior check of `c9e8503`). Must verify or trigger `release-images.yml` before deploying.
2. **Target subnet `172.30.0.0/24` collision check pending** on the Plesk host (`docker network inspect`). Override `ICPE_PLESK_SUBNET` / `ICPE_PLESK_IP_RANGE` / `ICPE_PLESK_GATEWAY` if needed.
3. **Host resource capacity check pending** (~4.7 GiB RAM steady-state limit across all ICPE containers alongside existing Plesk services and existing MinIO).
4. **End-to-end live runtime boot** (`tls-init` → `redis`/`minio` TLS → `migrate` → `api` → `frontend` → workers) and **Plesk GUI Nginx reverse proxy** must be verified during an approved staging/initial controlled startup. (Pinned MinIO image `User=65532` has been verified locally via `docker image inspect`.)
5. **Backup & monitoring automation:** Host-side `pg_dump`/MinIO backups and alerting are separate from the Plesk Compose stack and should be configured before production traffic.

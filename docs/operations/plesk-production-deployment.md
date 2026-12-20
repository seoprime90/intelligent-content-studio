# ICPE Plesk Production Deployment Runbook & Codex Review Brief

> **Status:** Prepared for independent review (Codex) and Product Owner approval. **Not deployed.**
> **Target:** Plesk Obsidian 18.0.83 / Debian 13 / Docker 29.10.2 / Docker Compose v5.8.1
> **Domain:** `https://icpe.pakzhi.com` (TLS managed by Plesk Nginx; public DNS is IPv4-only)
> **Source branch:** `deployment/plesk-ipv4-pakzhi` (based on `main` @ `a075c2ac98a295026f7f9efc87713625e1ce99dc`)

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
The release workflow completed successfully. This confirms publication by CI, but does not yet
confirm a successful pull from the production Plesk host.

### Public DNS and IPv4-only requirement

For `icpe.pakzhi.com`, configure an IPv4 `A` record pointing to the verified public IPv4 address
of the Plesk host. Do not publish an `AAAA` record for this hostname. Do not disable IPv6 globally
on the host or alter Docker daemon networking. DNS A/AAAA policy controls public hostname resolution;
it does not prove that the host or Docker bridge has IPv6 disabled.

## 4. Internal TLS (`tls-init`) — Zero Weakened Security

Because `backend/src/icpe/config.py` strictly enforces `rediss://` (`REDIS_URL`) and `MINIO_USE_SSL=true` when `ICPE_ENV=production`, TLS cannot be disabled.

`tls-init` runs once per stack startup using `${ICPE_BACKEND_IMAGE}` (already contains Python 3.13 + `cryptography`, requiring **no extra external image pull and no `apk add`**):

1. Writes to the dedicated named volume `icpe_plesk_internal_certs`.
2. **Idempotent:** If CA or leaf cert+key files already exist and are non-empty, they are preserved and **not** rotated on restart.
3. **Least-privilege permissions:**
   - `internal-ca.key`: `0600` (`0:0`) — unreadable by non-root runtime containers (`redis`, `minio`, `api`, `workers`).
   - `internal-ca.crt`: `0644`
   - `redis/redis.key`: `0600` (`999:999` — `redis:7-alpine` user)
   - `redis/redis.crt` & `redis/internal-ca.crt`: `0644`
   - `minio/private.key`: `0600` (`65532:65532` — verified from the pinned MinIO image configuration)
   - `minio/public.crt` & `minio/CAs/internal-ca.crt`: `0644`
4. Backend containers (`migrate`, `api`, workers) mount `icpe_plesk_internal_certs:/certs:ro`, append the internal CA certificate to the system CA bundle, and export `SSL_CERT_FILE=/tmp/icpe-ca-bundle.crt`.

### Certificate Expiration & Manual Rotation Procedure

- **Internal CA lifetime:** `3650` days (10 years). `tls-init` preserves a valid existing CA.
- **Leaf certificate lifetime (`redis`, `minio`):** Controlled by `INTERNAL_CERT_DAYS` (default `825` days).
- **Manual leaf rotation:** Back up the certificate volume, remove only the relevant leaf key/certificate pairs, rerun `tls-init`, then restart dependent services. Never delete the CA key/certificate during leaf rotation.
- **Manual CA rotation:** Requires a coordinated maintenance window and restart of all TLS-enabled services.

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
- **Origin & Network:** `ICPE_CORS_ORIGINS` (`https://icpe.pakzhi.com`), optional `ICPE_PLESK_SUBNET`, `ICPE_PLESK_IP_RANGE`, `ICPE_PLESK_GATEWAY`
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

### Why `location ^~ /api/` is Required (Nginx Precedence)

Plesk's Docker Proxy Rule for the frontend generates a **regex** location block:

```nginx
location ~ ^/.* {
    proxy_pass http://127.0.0.1:13000;
}
```

In Nginx location matching order, regex locations (`~`) **beat** plain prefix locations (`location /api/`). That causes `/api/v1/*` requests to hit the frontend container and return `404` HTML.

Using **`location ^~ /api/`** stops regex evaluation and deterministically routes every `/api/*` request to the loopback-only FastAPI backend (`127.0.0.1:18000`), while keeping Plesk's existing Docker Proxy Rule for `/` → `127.0.0.1:13000` (avoiding any duplicate `location /` error).

### Persistent Configuration (Survives Plesk Regeneration)

1. Keep the Plesk Docker Proxy Rule routing `/` → `http://127.0.0.1:13000` (frontend).
2. In **Plesk → Domains → `icpe.pakzhi.com` → Apache & Nginx Settings → Additional nginx directives**, paste the exact contents of `deploy/plesk/icpe-nginx-additional.conf`:

```nginx
client_max_body_size 12m;

location ^~ /api/ {
    proxy_pass http://127.0.0.1:18000;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Real-IP $remote_addr;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto https;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 60s;
    proxy_connect_timeout 10s;
}
```

Plesk persists **Additional nginx directives** in the domain's `vhost_nginx.conf`, which survives Plesk's automatic `nginx.conf` regeneration. Never edit the generated `nginx.conf` directly.

### Same-Origin Auth, Cookies & CSRF Behavior

- Frontend uses `VITE_ICPE_API_URL=/api/v1` (same origin `https://icpe.pakzhi.com`).
- Auth cookies use `HttpOnly`, `SameSite=Lax`, and `Secure` (over HTTPS). Setting `X-Forwarded-Proto https` ensures FastAPI/uvicorn (`--proxy-headers --forwarded-allow-ips ${ICPE_PLESK_GATEWAY:-172.30.0.1}`) treats requests as HTTPS.
- `icpe_csrf` cookie is readable by frontend JS on the same origin and sent as `X-CSRF-Token`.

### Post-Apply Verification Commands (Read-Only Smoke Checks)

```bash
# 1. Public API readiness returns HTTP 200 JSON (NOT frontend HTML)
curl -fsS -i https://icpe.pakzhi.com/api/v1/health/ready

# 2. Unauthenticated /api/v1/auth/me returns HTTP 401 JSON (NOT frontend 404 HTML)
curl -sS -o /dev/null -w "%{http_code} %{content_type}\n" https://icpe.pakzhi.com/api/v1/auth/me

# 3. Frontend root returns HTTP 200 HTML
curl -sS -o /dev/null -w "%{http_code} %{content_type}\n" https://icpe.pakzhi.com/

# 4. Verify POST /api/v1/auth/refresh without cookie returns auth error JSON (not 404 HTML)
curl -sS -X POST -o /dev/null -w "%{http_code} %{content_type}\n" https://icpe.pakzhi.com/api/v1/auth/refresh
```

> Confirm in Plesk that **Proxy mode** allows Nginx to handle `/` and `/api/` directly without Apache intercepting `/api/` routes. Also confirm `nginx -t` passes (Plesk runs config validation automatically on Save/Apply).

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

Total ceiling: **6.75 vCPU / 5.50 GiB RAM (5632 MiB)** (excluding one-shot init/migrate once exited: **6.00 vCPU / 5.00 GiB RAM (5120 MiB)**).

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

1. **Production Plesk pull verification for `a075c2ac98a295026f7f9efc87713625e1ce99dc` pending:** The release workflow published both immutable images to GHCR, but pulling them from the production Plesk host has not yet been executed.
2. **Target subnet `172.30.0.0/24` collision check pending** on the Plesk host (`docker network inspect`). Override `ICPE_PLESK_SUBNET` / `ICPE_PLESK_IP_RANGE` / `ICPE_PLESK_GATEWAY` if needed.
3. **Host resource capacity check pending** (`5.00 GiB` / `5120 MiB` RAM steady-state limit, `5.50 GiB` / `5632 MiB` total ceiling across all ICPE containers alongside existing Plesk services and existing MinIO).
4. **End-to-end live runtime boot** (`tls-init` → `redis`/`minio` TLS → `migrate` → `api` → `frontend` → workers) and **Plesk GUI Nginx reverse proxy** must be verified during an approved staging/initial controlled startup. (Pinned MinIO image `User=65532` has been verified locally via `docker image inspect`.)
5. **Backup & monitoring automation:** Host-side `pg_dump`/MinIO backups and alerting are separate from the Plesk Compose stack and should be configured before production traffic.

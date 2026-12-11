# ICPE Production Deployment & Portability Guide

This guide documents the isolated `icpe-prod` Docker Compose deployment (`docker-compose.prod.yml`) for `icpe.pishrotak.ir` and any compatible Linux host.

## 1. Architecture & Security Invariants
- **Separate Project & Isolation:** Compose project `icpe-prod` with dedicated bridge network `icpe_prod_net` (`172.29.0.0/24`, dynamic range `172.29.0.128/25`, static proxy IP `172.29.0.10`) and independent named volumes (`icpe_prod_pg_data`, `icpe_prod_redis_data`, `icpe_prod_minio_data`, `icpe_prod_caddy_data`, `icpe_prod_caddy_config`). Never share staging volumes, databases, or credentials.
- **Public Ingress & Automatic ACME TLS:** Caddy (`caddy:2.9.1-alpine`) binds `80`/`443`, issues/renews Let's Encrypt certificates for `ICPE_DOMAIN` (`icpe.pishrotak.ir`), routes `/api/*` → `api:8000` and `/*` → `frontend:3000`, and exposes an internal-only `127.0.0.1:8080/api/v1/health/live` listener for its container healthcheck.
- **Trusted Proxy Boundary:** Uvicorn trusts forwarded headers only from Caddy's pinned static IP `172.29.0.10` (hardcoded in `docker-compose.prod.yml` and not overridable via environment variables).
- **Internal TLS (`rediss://` & MinIO HTTPS):**
  - `redis:7-alpine` runs TLS-only (`--port 0 --tls-port 6379`) with password auth (`REDISCLI_AUTH` / `rediss://`).
  - MinIO (`cgr.dev/chainguard/minio` pinned digest) runs HTTPS (`--certs-dir /etc/minio/certs`) with `MINIO_USE_SSL=true`.
  - Backend containers mount `deploy/prod/certs/internal-ca.crt` read-only and build `/tmp/icpe-ca-bundle.crt` (`ca-certificates.crt` + `internal-ca.crt`, exported via `SSL_CERT_FILE`) so both internal TLS and external public HTTPS calls verify cleanly.
- **Feature Guardrails:** `CP07_WORKFLOWS_ENABLED=false` (hardcoded); WordPress publishing remains draft-only.

## 2. GHCR Image Naming, Tagging & Version Selection
Images are built by `.github/workflows/release-images.yml` using `GITHUB_TOKEN` (`contents: read`, `packages: write`) on `main` pushes, `v*.*.*` tags, and manual `workflow_dispatch`:
- **Backend / Workers:** `ghcr.io/<owner>/icpe-backend:sha-<full_git_sha>` (plus semver tags on `v*.*.*` releases)
- **Frontend:** `ghcr.io/<owner>/icpe-frontend:sha-<full_git_sha>` (plus semver tags on `v*.*.*` releases)

Always pin `ICPE_BACKEND_IMAGE` and `ICPE_FRONTEND_IMAGE` in `.env.prod` to an immutable `sha-<full_git_sha>` (or release) tag before running `docker compose pull`—never build images on the production VPS.

## 3. Server Portability & Migration Points
`docker-compose.prod.yml` has zero Hetzner-specific APIs or hardcoded host paths. To move to another Linux server:
1. Install Docker Engine + Docker Compose plugin and allow `80/tcp`, `443/tcp` (and your SSH port) in the host firewall.
2. Clone the repository at the target commit and copy `.env.prod.example` → `.env.prod` (`chmod 600`). Adjust `ICPE_DOMAIN`, `ICPE_CORS_ORIGINS`, and `ACME_EMAIL` if the domain changes.
3. Run `./deploy/prod/generate-internal-certs.sh` to generate host-local internal CA/TLS certs for Redis and MinIO (ensure key files are readable by container UIDs `999` for Redis and `10001` for MinIO, or `chmod 640` with appropriate group/owner).
4. Restore PostgreSQL (`pg_restore`) and MinIO data (`mc mirror`) into the new server's volumes before starting `api` and workers.

## 4. Bootstrap Sequence (After `PROD-01` Firewall & DNS Verification)
```bash
# 0. Log in to GHCR with a read-only `read:packages` PAT (GHCR packages are private by default)
echo "<GHCR_READ_PAT>" | docker login ghcr.io -u <github-user> --password-stdin

# 1. Generate internal CA + Redis/MinIO TLS certs (outside Git)
./deploy/prod/generate-internal-certs.sh

# 2. Pull immutable GHCR images
docker compose -f docker-compose.prod.yml --env-file .env.prod pull

# 3. Start PostgreSQL, Redis (TLS), and MinIO (TLS)
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d postgres redis minio

# 4. Run Alembic migrations, provision non-owner roles, seed ai_capabilities, and create MinIO bucket
docker compose -f docker-compose.prod.yml --env-file .env.prod --profile init run --rm migrate

# 5. Start API, Nitro frontend, Caddy proxy, and workers
docker compose -f docker-compose.prod.yml --env-file .env.prod up -d
```

## 5. Backup, Restore & Rollback
- **Daily Backup:** Run `./deploy/prod/backup.sh` (cron-safe; creates `0600` `pg_dump -Fc` verified with `pg_restore --list` plus MinIO archive in `/var/backups/icpe-prod`) and sync off-host.
- **Non-Destructive Restore Drill:** Run `./deploy/prod/restore-drill.sh /var/backups/icpe-prod/icpe_prod_pg_<timestamp>.dump` to verify restore into an isolated ephemeral Postgres 17 container without touching live data.
- **Application Rollback:** Update `ICPE_BACKEND_IMAGE` / `ICPE_FRONTEND_IMAGE` in `.env.prod` to the previous verified `sha-<commit>` tag and run `docker compose -f docker-compose.prod.yml --env-file .env.prod up -d` (never `down -v`).
- **Database Rollback:** Forward-fix migrations only for live data (never `alembic downgrade` on live production data).

# ICPE Temporary Staging Deployment & Teardown Guide

This guide documents the isolated `icpe-staging` Docker Compose deployment on a 4 vCPU / 8 GiB RAM Debian 13 VPS.

## 1. Security & Architecture Invariants
- `CP07_WORKFLOWS_ENABLED=false` (the optional `workflow-coordinator` worker is not started).
- WordPress integration remains draft-only (no public publishing).
- `postgres`, `redis`, and `minio` expose **zero** host ports and remain reachable only on `icpe_staging_net` (`172.28.0.0/24`).
- `proxy` (Nginx) binds strictly to `127.0.0.1:8080`, routing `/api/*` to FastAPI (`api:8000`) and all other paths to Nitro (`frontend:3000`). Access the UI/API from an operator workstation via SSH local port forwarding (`ssh -L 8080:127.0.0.1:8080 ...`).
- Uvicorn trusts proxy headers only from Nginx's pinned static bridge IP (`172.28.0.10` on `icpe_staging_net`, hardcoded in `docker-compose.staging.yml` and not overridable via environment variables).

## 2. VPS Prerequisites (One-Time Interactive `sudo`)
1. Install `git`, Docker Engine, and `docker-compose-plugin`.
2. Add the operator user (`amdvpnhtz`) to the `docker` group and start a fresh SSH session.
3. Clone `https://github.com/seoprime90/intelligent-content-studio` (on the approved `main` commit) into `/opt/icpe-staging`.

## 3. Generate Staging Secrets (Outside Git)
Copy `.env.staging.example` to `/opt/icpe-staging/.env.staging` (`chmod 600 /opt/icpe-staging/.env.staging`) and populate:
- Distinct strong passwords for `POSTGRES_PASSWORD`, `STAGING_APP_RUNTIME_PASSWORD`, `STAGING_AUTH_LOGIN_PASSWORD`, and `MINIO_SECRET_KEY`.
- A 32-byte URL-safe base64 Fernet key for `ICPE_CREDENTIAL_ENCRYPTION_KEY`.
- An Ed25519 keypair for `ICPE_JWT_PRIVATE_KEY_PEM` and `ICPE_JWT_VERIFICATION_KEYS` (`ICPE_JWT_ACTIVE_KID=staging-k1`).

## 4. Build, Migrate, Bootstrap & Start
Run from `/opt/icpe-staging`:

```bash
# 1. Build backend and frontend images
docker compose -f docker-compose.staging.yml --env-file .env.staging build

# 2. Start PostgreSQL, Redis, and MinIO
docker compose -f docker-compose.staging.yml --env-file .env.staging up -d postgres redis minio

# 3. Run Alembic migrations, provision non-owner DB roles, seed ai_capabilities, and create MinIO bucket
docker compose -f docker-compose.staging.yml --env-file .env.staging --profile init run --rm migrate

# 4. Start API, Nitro frontend, Nginx proxy, and independent workers
docker compose -f docker-compose.staging.yml --env-file .env.staging up -d
```

## 5. Operator Admin Bootstrap & Verification
```bash
# Bootstrap initial tenant owner (interactive password prompt)
docker compose -f docker-compose.staging.yml --env-file .env.staging exec -it api \
  uv run --no-sync icpe auth bootstrap-admin \
  --email admin@example.com --tenant-id tenant-staging-001 --tenant-name "Staging Tenant"

# Verify container status and health
docker compose -f docker-compose.staging.yml --env-file .env.staging ps
curl -s http://127.0.0.1:8080/api/v1/health/ready
```

## 6. Teardown Checklist (Do Not Execute Until Staging Validation Is Complete)
1. Preserve any required logs, benchmark JSON outputs, or `pg_dump` snapshots off-host first.
2. Stop and remove containers, networks, and staging volumes:
   ```bash
   docker compose -f docker-compose.staging.yml --env-file .env.staging down -v --remove-orphans
   ```
3. Securely delete `/opt/icpe-staging/.env.staging` (`shred -u /opt/icpe-staging/.env.staging` or `rm -f`).
4. Remove `/opt/icpe-staging` and prune unused Docker images (`docker image prune -a`).
5. Close any active SSH ControlMaster sockets (`ssh -S ~/.ssh/cm-icpe-staging -O exit ...`).

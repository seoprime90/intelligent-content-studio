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

## 5. Backup, Restore, Encryption & Handover Operations
- **Initial Tenant Owner Bootstrap (Interactive, Masked Prompt):** Run with a TTY (no `-T`, no `--password-stdin`) so the CLI uses its masked `getpass` prompt with confirmation (minimum 12 characters):
  ```bash
  docker compose -f docker-compose.prod.yml --env-file .env.prod exec api \
    uv run --no-sync icpe auth bootstrap-admin \
      --email "<owner-email>" \
      --tenant-id "<tenant-id>" \
      --tenant-name "<tenant-name>" \
      --ensure
  ```
  Never pipe a password through `exec -T` from an interactive terminal (stdin would be echoed).
- **9Router Provider Setup:** Run `python3 deploy/prod/configure-9router.py` in an interactive SSH session. It prompts for the owner login and 9Router API key with `getpass`, stores the key only via `PATCH /api/v1/ai/providers/{id}` (Fernet-encrypted CredentialVault), registers the model, and runs a bounded `POST /api/v1/ai/models/{id}/test`. Output is allowlisted and redacted. Keep `CP07_WORKFLOWS_ENABLED=false`.
- **Daily Scheduled Backup (`cron`):** Run `./deploy/prod/backup.sh` daily via `flock` (`0 3 * * * cd /opt/icpe-prod && /usr/bin/flock -n /var/backups/icpe-prod/.backup.lock ./deploy/prod/backup.sh >> /var/backups/icpe-prod/cron.log 2>&1`). Creates `0600` `pg_dump -Fc` (verified via `pg_restore --list`) and MinIO `.tar.gz` in `/var/backups/icpe-prod` with `14`-day retention (`BACKUP_RETENTION_DAYS`).
- **Client-Side Encryption & Off-Host Replication (`.backup.env`):**
  - Generate a dedicated `0600` backup encryption key outside `.env.prod` (`openssl rand -base64 32 > /opt/icpe-prod/.backup-enc-key && chmod 600 /opt/icpe-prod/.backup-enc-key`) and store a copy off-host.
  - Set `BACKUP_ENCRYPTION_KEY_FILE=/opt/icpe-prod/.backup-enc-key` in `/opt/icpe-prod/.backup.env` (`0600`) to produce `.dump.enc` and `.tar.gz.enc` (`AES-256-CBC`, `PBKDF2`, `600000` iterations).
  - Set `BACKUP_REMOTE_TARGET=<user>@<backup-host>:<dir>` (and optional `BACKUP_REMOTE_SSH_KEY`) in `.backup.env` to `rsync` encrypted `.enc` archives off-host over SSH (`backup.sh` refuses off-host sync if encryption is disabled).
  - Decrypt an archive before restore: `openssl enc -d -aes-256-cbc -pbkdf2 -iter 600000 -pass file:/opt/icpe-prod/.backup-enc-key -in <file>.enc -out <file>`.
- **Google Drive Off-Host Replication (`rclone`, no paid services):**
  1. Install: `sudo apt-get install -y rclone`.
  2. Use a dedicated Google account for ICPE backups. Run `rclone config` → `n` (new) → name `icpe-gdrive` → storage `drive` → leave client ID/secret empty (or use your own OAuth client) → scope `drive.file` (rclone can access only files it creates) → leave root folder empty → `n` for advanced config → `n` for auto config. On a workstation with a browser and rclone installed, run the printed `rclone authorize "drive" "..."` command, sign in with the dedicated account, and paste the token back. The token is stored in `~/.config/rclone/rclone.conf` (`0600`).
  3. `rclone mkdir icpe-gdrive:icpe-prod-backups` and add `BACKUP_RCLONE_REMOTE=icpe-gdrive:icpe-prod-backups` (optional `BACKUP_RCLONE_RETENTION_DAYS`, default `30`) to `.backup.env`.
  4. `backup.sh` uploads only the `.enc` archives (refuses if encryption is disabled), verifies remote size equals local size, and prunes remote archives older than the retention window (Drive trash keeps them for 30 more days).
  - **Recovery requirements:** (a) access to the dedicated Google account, (b) the backup encryption key (`.backup-enc-key`, kept off-host separately from Drive), (c) `rclone copy icpe-gdrive:icpe-prod-backups/<file>.enc .` (or download via the Drive web UI), then decrypt with `openssl` as above and run `restore-drill.sh` before any real restore.
- **Failure Alerts & Status:** `backup.sh` writes `OK` / `FAILED` to `/var/backups/icpe-prod/LAST_STATUS`, logs to syslog/journald (`icpe-prod-backup`), and posts JSON alerts to `BACKUP_ALERT_WEBHOOK_URL` if configured in `.backup.env`.
- **Non-Destructive Restore Drill:** Run `./deploy/prod/restore-drill.sh /var/backups/icpe-prod/icpe_prod_pg_<timestamp>.dump` to verify restore into an isolated ephemeral Postgres 17 container without touching live data.
- **Application Rollback:** Update `ICPE_BACKEND_IMAGE` / `ICPE_FRONTEND_IMAGE` in `.env.prod` to the previous verified `sha-<commit>` tag and run `docker compose -f docker-compose.prod.yml --env-file .env.prod up -d` (never `down -v`).
- **Database Rollback:** Forward-fix migrations only for live data (never `alembic downgrade` on live production data).

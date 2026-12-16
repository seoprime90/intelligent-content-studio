# ICPE Production Readiness & Operations Checklist

This document defines the mandatory security, configuration, database, CI, and recovery checks required before deploying ICPE outside local development.

Operator account bootstrap and password recovery procedures are documented in [Operator Authentication CLI](operator-auth-cli.md).

---

## 1. Control Implementation Matrix

To keep operational ownership unambiguous, each control is categorized by what is already enforced in repository code versus what operators must provision externally or what remains unimplemented.

| Area | Implemented & Code-Enforced in Repo | Documented / Operator-Configured at Deploy Time | Not Yet Implemented in Repo |
| --- | --- | --- | --- |
| **Auth & Production Config** | `Settings.validate_production_security` fails startup when `ICPE_ENV=production` uses `dev_header`, invalid Ed25519 JWT keys, shared/invalid auth and runtime database URLs, or missing/invalid `ICPE_CREDENTIAL_ENCRYPTION_KEY`; `CredentialVault` refuses ephemeral keys when `allow_ephemeral=False`; CORS loopback wildcard regex disabled in production. | Generate high-entropy keys, inject via secret manager, set `ICPE_CORS_ORIGINS` to production HTTPS origin(s), terminate TLS/HTTPS at ingress, and configure Uvicorn `--forwarded-allow-ips=<CIDR>` for trusted proxies. | Automated secret rotation / KMS envelope integration. |
| **Health & Readiness** | `GET /api/v1/health/live` (process liveness -> `200`); `GET /api/v1/health` and `GET /api/v1/health/ready` check both PostgreSQL (`SELECT 1`) and Redis (`PING`) and return `200` only when both are `"ok"` or `503 Service Unavailable` when degraded. | Wire orchestrator/load-balancer liveness & readiness probes and external alerting on sustained `503` responses. | Metrics exporter / alert routing webhook config in repo. |
| **PostgreSQL RLS & Least Privilege** | Migration `0004_internal_auth` enables `FOR ALL` RLS policies keyed by `app.current_tenant_id` with `USING` and `WITH CHECK`; domain routes use `get_tenant_db()` and auth routes use `get_auth_db()`, with separated roles `icpe_migrator`, `icpe_app_runtime`, `icpe_auth_login` / `icpe_auth_lookup`, and `icpe_mcp_readonly`. | Create & connect FastAPI with a **non-owner, `NOSUPERUSER`, `NOBYPASSRLS`** runtime DB role (`icpe_app_runtime`), separate from the schema migration owner role, and provision `icpe_mcp_readonly` securely. | Dedicated migration/automation creating the non-owner runtime role or adding `FORCE ROW LEVEL SECURITY` + owner-bypass policy testing. |
| **Test & CI Isolation** | `pytest` fixtures require explicit `ICPE_TEST_DATABASE_URL` ending in `_test` (rejecting `dev`/`prod`/`staging`/missing targets), never read generic `DATABASE_URL`, and isolate `ICPE_ENV=test` from local `.env` files; CI uses SHA-pinned actions, `timeout-minutes: 15`, `bun install --frozen-lockfile`, isolated `postgres:17-alpine` + `redis:7-alpine`, and zero secrets. | Follow temporary operational Git governance ([`docs/development/git-workflow.md`](../development/git-workflow.md)) requiring feature branches, passing CI, independent review, and Product Owner merge approval (tracked under [`RISK-GIT-001`](risk-register.md#risk-git-001)). | Server-enforced GitHub branch protection on private `main` (`RISK-GIT-001` — unavailable on GitHub Free for private repositories; operational controls are not server-enforced) and automated CD / staging deployment pipeline. |
| **Backups & Disaster Recovery** | — | Manual `pg_dump` / `pg_restore` operator commands documented below. | **Automated scheduled backups, offsite snapshot retention, and automated restore verification jobs.** |

---

## 2. GitHub Actions CI Secrets & Variables

- Workflow files: [`.github/workflows/sei-backend-ci.yml`](../../.github/workflows/sei-backend-ci.yml), [`.github/workflows/sei-frontend-ci.yml`](../../.github/workflows/sei-frontend-ci.yml), [`.github/workflows/sei-pr-status-reporter.yml`](../../.github/workflows/sei-pr-status-reporter.yml), and [`.github/workflows/release-images.yml`](../../.github/workflows/release-images.yml)
- **Required GitHub Repository Secrets:** **None.** CI runs strictly with ephemeral test-only configuration against isolated `postgres:17-alpine` and `redis:7-alpine` service containers and `respx`-mocked external APIs.
- **Required GitHub Repository Variables:** **None.**
- External credentials (`WP_TEST_*`, `JEV_API_KEY`, `NINE_ROUTER_*`, `GSC_*`) must **never** be added to CI logs or PR workflows.
- Local backend pytest runs require explicit isolation via `ICPE_TEST_DATABASE_URL` (pointing to an isolated `*_test` PostgreSQL database, e.g. `postgresql+asyncpg://icpe:icpe_dev_password@localhost:5433/icpe_test`); generic `DATABASE_URL` is never used for destructive test setup/teardown.

---

## 3. Production Authentication & Encryption Configuration

| Setting | Required Production Value | Enforcement / Notes |
| --- | --- | --- |
| `ICPE_ENV` | `production` | **Code-enforced:** enables strict production config validator in `icpe.config.Settings` and disables local `localhost`/`127.0.0.1` wildcard CORS regex in `icpe.main`. |
| `ICPE_AUTH_MODE` | `bearer_jwt` | **Code-enforced:** `Settings` rejects `dev_header` in production; `get_tenant_context` requires signed Bearer JWT with `tenant_id` / `sub` claims. |
| `ICPE_JWT_ACTIVE_KID` | Active Ed25519 key identifier | **Code-enforced:** must be present in `ICPE_JWT_VERIFICATION_KEYS`. |
| `ICPE_JWT_PRIVATE_KEY_PEM` | Ed25519 private key PEM | **Code-enforced:** parsed as Ed25519 and must match active public key. |
| `ICPE_JWT_VERIFICATION_KEYS` | JSON map of key identifiers to Ed25519 public key PEMs | **Code-enforced:** non-empty valid Ed25519 key map. |
| `ICPE_AUTH_DATABASE_URL` | `postgresql+asyncpg` URL for `icpe_auth_login` | **Code-enforced:** non-placeholder password, separate URL and username from runtime `DATABASE_URL`. |
| `DATABASE_URL` | `postgresql+asyncpg` URL for `icpe_app_runtime` | **Code-enforced:** non-placeholder password, separate URL and username from `ICPE_AUTH_DATABASE_URL`. |
| `ICPE_CREDENTIAL_ENCRYPTION_KEY` | Valid 32-byte URL-safe base64 Fernet key | **Code-enforced:** `Settings` and `CredentialVault(..., allow_ephemeral=False)` reject empty or invalid Fernet keys in production (no fallback key derivation). Generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. |
| `ICPE_CORS_ORIGINS` | Explicit HTTPS origin allowlist | **Operator-configured:** set only production frontend HTTPS origin(s), never `*`. |
| `VITE_ICPE_API_URL` | Public HTTPS API URL (`/api/v1`) | **Operator-configured:** browser public variable; contains no secrets. |

---

## 4. Secret Management

- Store all production secrets (`ICPE_JWT_PRIVATE_KEY_PEM`, `ICPE_CREDENTIAL_ENCRYPTION_KEY`, distinct `DATABASE_URL` and `ICPE_AUTH_DATABASE_URL`, `REDIS_URL`, `JEV_API_KEY`, `NINE_ROUTER_API_KEY`, per-site WordPress App Passwords, GSC Service Account JSON) in a dedicated Secret Manager / encrypted runtime environment — **never** in Git, `.env.example`, or frontend code.
- WordPress integration accounts should use a dedicated **Read-Only / Editor** WordPress Application Password unless explicit publishing workflows are enabled in a later phase.
- Google Search Console Service Accounts must be granted **Restricted (read-only)** access on the target property with OAuth scope `https://www.googleapis.com/auth/webmasters.readonly` only.
- Key rotation plan (operator-executed; no built-in rotation job):
  - Rotate Ed25519 keys by adding a verification key, switching `ICPE_JWT_ACTIVE_KID` and `ICPE_JWT_PRIVATE_KEY_PEM`, then retiring the old verification key after its tokens expire.
  - Rotating `ICPE_CREDENTIAL_ENCRYPTION_KEY` requires re-encrypting `site_integrations.encrypted_credentials` and `ai_providers.encrypted_credentials` using `MultiFernet` or a controlled re-encryption script before removing the old key.

---

## 5. PostgreSQL Row-Level Security (RLS) & Database Privilege Model

- **Code-Enforced Today:** Migration `0004_internal_auth` enables RLS (`ENABLE ROW LEVEL SECURITY`) and `FOR ALL` policies using `NULLIF(current_setting('app.current_tenant_id', true), '')` with both `USING` and `WITH CHECK` on tenant-scoped domain tables. `get_tenant_db()` sets the transaction-local tenant GUC; auth endpoints use the isolated `get_auth_db()` pool.
- **Important PostgreSQL Table-Owner Bypass Caveat:**
  - Migration `0004_internal_auth` uses `ENABLE ROW LEVEL SECURITY` without `FORCE ROW LEVEL SECURITY`.
  - In PostgreSQL, **table owners (the role that creates the tables via Alembic) and any `SUPERUSER` or `BYPASSRLS` role automatically bypass `ENABLE ROW LEVEL SECURITY` policies**.
  - **Operator Requirement Before Production Launch:**
    1. Run Alembic schema migrations under a dedicated migration/owner role.
    2. Configure `DATABASE_URL` for non-owner `icpe_app_runtime` (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`) and `ICPE_AUTH_DATABASE_URL` for `icpe_auth_login` / `icpe_auth_lookup`, with distinct database usernames.
    3. Verify with an automated integration check that runtime queries fail closed (`0 rows`) when `app.current_tenant_id` is unset.
  - Confirm `icpe_mcp_readonly` (if provisioned) remains `NOSUPERUSER NOBYPASSRLS`, `default_transaction_read_only = on`, and lacks `SELECT` on `encrypted_credentials`.

---

## 6. Database Backup & Restore (PostgreSQL 17)

> **Status:** Automated backup orchestration, scheduling, and retention management are **not yet implemented** in this repository. Before going live in production, operators must implement managed PostgreSQL snapshots or an external scheduled backup job and regularly test restores.

- **Manual Pre-Deploy Snapshot Command (Operator-Run):**
  ```bash
  pg_dump --format=custom --no-owner --no-acl "$DATABASE_URL_PLAIN" -f "icpe_backup_$(date -u +%Y%m%dT%H%M%SZ).dump"
  ```
- **Manual Restore Verification Drill (Isolated Staging DB):**
  ```bash
  createdb icpe_restore_verify
  pg_restore --no-owner --no-acl -d icpe_restore_verify icpe_backup_<timestamp>.dump
  ```
- Confirm `tenants`, `sites`, `site_integrations`, `content_pages`, `keywords`, `page_keywords`, `keyword_metrics`, `ai_providers`, and `domain_events` counts match source snapshots, and verify RLS remains enabled on all tenant tables (`SELECT tablename, rowsecurity, rowsecurity_forced FROM ...` or `SELECT relname, relrowsecurity, relforcerowsecurity FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r';`).

---

## 7. Migration & Rollback Strategy

- **Forward Migration Order (`backend/alembic/versions/`):**
  1. `bf72f4fa173c` — `initial_seo_intelligence`
  2. `870875bbbf4b` — `multi_provider_ai`
  3. `0003_rls_and_mcp` — `Enable PostgreSQL Row-Level Security and restrict MCP readonly credential columns`
  4. `0004_internal_auth` — internal auth roles, tenant lookup RLS, and `FOR ALL` domain RLS
- **Release Procedure:**
  1. Take a verified `pg_dump` snapshot before any schema change.
  2. Inspect pending SQL cleanly via `uv run alembic upgrade head --sql`.
  3. Run `uv run alembic upgrade head` using the migration role and verify `uv run alembic current` outputs the expected `(head)`.
- **Rollback Procedure:**
  - If an application regression occurs without incompatible schema drops, roll back the application container first.
  - For live workflow data, destructive `alembic downgrade` is **prohibited**; disable workflows (`CP07_WORKFLOWS_ENABLED=false` with explicit Product Owner authorization), gracefully drain workers, and apply forward-fix migrations (or restore from a pre-migration `pg_dump` snapshot only with explicit Product Owner authorization).

---

## 8. Monitoring, Liveness vs Readiness & Audit Logs

- **Liveness Probe (Process Responsiveness):**
  - Endpoint: `GET /api/v1/health/live`
  - Returns HTTP `200 OK` (`{"status": "alive", ...}`) whenever FastAPI is responsive. Does **not** query PostgreSQL or Redis so transient dependency blips do not trigger crash-loop restarts.
- **Readiness Probes (Traffic Routing & Dependency Health):**
  - Endpoints: `GET /api/v1/health` and `GET /api/v1/health/ready`
  - Executes both PostgreSQL `SELECT 1` and Redis `PING`.
  - Returns HTTP `200 OK` (`"status": "ok"`, `"database": "ok"`, `"redis": "ok"`) **only** when both PostgreSQL and Redis succeed.
  - Returns **HTTP `503 Service Unavailable`** (`"status": "degraded"`) if either PostgreSQL or Redis fails so load balancers stop routing traffic and health monitors alert immediately.
- **AI Provider Reliability & Budget Controls:**
  - Monitor `GET /api/v1/ai/logs` for elevated `timeout` / `error` / `open_circuit` rates (notably upstream 9Router 504 timeouts on heavy combo models) and `is_fallback == true` spikes.
  - Monitor `GET /api/v1/ai/usage` for token spikes and `estimated_cost_usd` vs `measured_cost_usd` (set `max_budget_usd_daily` on high-volume task profiles).
- **Configuration & Domain Audit Trail:**
  - `GET /api/v1/ai/audit-logs` (`domain_events` with `event_type = 'ai.config.updated'`) tracks provider updates, model registrations, and task routing/fallback rule changes per tenant and actor without exposing secrets.
  - `GET /api/v1/sites/{site_id}/sync/history` and `domain_events` (`site.sync.*`, `keyword.mapping.approved`, `intent.reviewed`) provide full synchronization and human-approval traceability.

---

## 9. Deployment & Recovery Procedure (Checklist)

1. Confirm GitHub Actions CI (`frontend` + `backend`) passes on the release commit.
2. Take a manual/managed PostgreSQL backup (`pg_dump`) and record current `alembic current` revision.
3. Validate production environment variables (`ICPE_ENV=production`, `ICPE_AUTH_MODE=bearer_jwt`, `ICPE_JWT_ACTIVE_KID`, `ICPE_JWT_PRIVATE_KEY_PEM`, `ICPE_JWT_VERIFICATION_KEYS`, `ICPE_CREDENTIAL_ENCRYPTION_KEY`, `ICPE_CORS_ORIGINS`, non-owner runtime `DATABASE_URL`, distinct auth `ICPE_AUTH_DATABASE_URL`, `REDIS_URL`).
4. Run `uv run alembic upgrade head` under the migration role, and seed the `ai_capabilities` catalog table under the migration/owner role before enabling `icpe_app_runtime` traffic (`icpe_app_runtime` intentionally holds `SELECT`-only access on `ai_capabilities`).
5. Start FastAPI (`uvicorn icpe.main:app`) and TanStack Start / Nitro server (`node .output/server/index.mjs`).
6. Verify `GET /api/v1/health/live` and `GET /api/v1/health/ready` return `200 OK`, Bearer auth rejects unauthenticated `/api/v1/sites` calls (`401`), and authenticated UI smoke checks succeed with zero console errors.
7. **Recovery:** On failed rollout, halt traffic, restore application build, disable workflows (`CP07_WORKFLOWS_ENABLED=false` with explicit Product Owner authorization) and gracefully drain workers rather than running `alembic downgrade` on live workflow data, and re-verify `/api/v1/health/ready` and RLS enforcement.

---

## 10. CP-07 Workflow Pre-Enablement & Operational Gates

- **Default Flag State:** `CP07_WORKFLOWS_ENABLED=false` in production until explicit Product Owner authorization is granted for enablement. Public WordPress publishing and n8n integration remain disabled/deferred.
- **Worker Process Gate:** Run `uv run icpe worker run workflow-coordinator` as an independent process/container (never `all` in staging/production) and verify `GET /readyz` returns `200 OK` against PostgreSQL 17.
- **Database Privilege & RLS Gate:** Verify `0014_cp07_workflow_core` is applied, `icpe_app_runtime` (`NOBYPASSRLS`) has `FORCE RLS` active on tenant-scoped workflow tables, and `icpe_mcp_readonly` has **no** grant on `workflow_dispatch`, `workflow_checkpoints`, or `workflow_checkpoint_writes`.
- **Runbooks & Rollback:** Operators must follow [cp07-workflow-runbooks.md](cp07-workflow-runbooks.md). Rollback of CP-07 uses `CP07_WORKFLOWS_ENABLED=false` + `SIGTERM` worker drain; never run destructive `alembic downgrade` on live workflow data.

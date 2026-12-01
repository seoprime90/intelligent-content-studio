# ICPE Production Readiness & Operations Checklist

This document defines the mandatory security, configuration, database, CI, and recovery checks required before deploying ICPE outside local development.

---

## 1. Control Implementation Matrix

To keep operational ownership unambiguous, each control is categorized by what is already enforced in repository code versus what operators must provision externally or what remains unimplemented.

| Area | Implemented & Code-Enforced in Repo | Documented / Operator-Configured at Deploy Time | Not Yet Implemented in Repo |
| --- | --- | --- | --- |
| **Auth & Production Config** | `Settings.validate_production_security` fails startup when `ICPE_ENV=production` uses `dev_header`, default/short `ICPE_JWT_SECRET` (`<32` chars or placeholder), or missing/invalid `ICPE_CREDENTIAL_ENCRYPTION_KEY`; `CredentialVault` refuses ephemeral keys when `allow_ephemeral=False`; CORS loopback wildcard regex disabled in production. | Generate high-entropy secrets, inject via secret manager, set `ICPE_CORS_ORIGINS` to production HTTPS origin(s), terminate TLS/HTTPS at ingress. | Automated secret rotation / KMS envelope integration. |
| **Health & Readiness** | `GET /api/v1/health/live` (process liveness -> `200`); `GET /api/v1/health` and `GET /api/v1/health/ready` check both PostgreSQL (`SELECT 1`) and Redis (`PING`) and return `200` only when both are `"ok"` or `503 Service Unavailable` when degraded. | Wire orchestrator/load-balancer liveness & readiness probes and external alerting on sustained `503` responses. | Metrics exporter / alert routing webhook config in repo. |
| **PostgreSQL RLS & Least Privilege** | Alembic migration `0003_rls_and_mcp` enables RLS policies keyed by `app.tenant_id` on tenant tables and revokes `encrypted_credentials` column access on `icpe_mcp_readonly` (when role exists). | Create & connect FastAPI with a **non-owner, `NOSUPERUSER`, `NOBYPASSRLS`** runtime DB role (`icpe_app_runtime`), separate from the schema migration owner role, and provision `icpe_mcp_readonly` securely. | Dedicated migration/automation creating the non-owner runtime role or adding `FORCE ROW LEVEL SECURITY` + owner-bypass policy testing. |
| **Test & CI Isolation** | `pytest` fixtures require explicit `ICPE_TEST_DATABASE_URL` ending in `_test` (rejecting `dev`/`prod`/`staging`/missing targets), never read generic `DATABASE_URL`, and isolate `ICPE_ENV=test` from local `.env` files; CI uses SHA-pinned actions, `timeout-minutes: 15`, `bun install --frozen-lockfile`, isolated `postgres:17-alpine` + `redis:7-alpine`, and zero secrets. | Follow temporary operational Git governance ([`docs/development/git-workflow.md`](../development/git-workflow.md)) requiring feature branches, passing CI, independent review, and Product Owner merge approval (tracked under [`RISK-GIT-001`](risk-register.md#risk-git-001)). | Server-enforced GitHub branch protection on private `main` (`RISK-GIT-001` — unavailable on GitHub Free for private repositories; operational controls are not server-enforced) and automated CD / staging deployment pipeline. |
| **Backups & Disaster Recovery** | — | Manual `pg_dump` / `pg_restore` operator commands documented below. | **Automated scheduled backups, offsite snapshot retention, and automated restore verification jobs.** |

---

## 2. GitHub Actions CI Secrets & Variables

- Workflow file: [`.github/workflows/ci.yml`](../../.github/workflows/ci.yml)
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
| `ICPE_JWT_SECRET` | `>= 32` random high-entropy bytes | **Code-enforced:** `Settings` rejects empty, short (`<32`), default, `dev-*`, or `change-me*` strings in production without echoing secret values in errors. |
| `ICPE_CREDENTIAL_ENCRYPTION_KEY` | Valid 32-byte URL-safe base64 Fernet key | **Code-enforced:** `Settings` and `CredentialVault(..., allow_ephemeral=False)` reject empty or invalid Fernet keys in production (no fallback key derivation). Generate with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`. |
| `ICPE_CORS_ORIGINS` | Explicit HTTPS origin allowlist | **Operator-configured:** set only production frontend HTTPS origin(s), never `*`. |
| `VITE_ICPE_API_URL` | Public HTTPS API URL (`/api/v1`) | **Operator-configured:** browser public variable; contains no secrets. |

---

## 4. Secret Management

- Store all production secrets (`ICPE_JWT_SECRET`, `ICPE_CREDENTIAL_ENCRYPTION_KEY`, `DATABASE_URL`, `REDIS_URL`, `JEV_API_KEY`, `NINE_ROUTER_API_KEY`, per-site WordPress App Passwords, GSC Service Account JSON) in a dedicated Secret Manager / encrypted runtime environment — **never** in Git, `.env.example`, or frontend code.
- WordPress integration accounts should use a dedicated **Read-Only / Editor** WordPress Application Password unless explicit publishing workflows are enabled in a later phase.
- Google Search Console Service Accounts must be granted **Restricted (read-only)** access on the target property with OAuth scope `https://www.googleapis.com/auth/webmasters.readonly` only.
- Key rotation plan (operator-executed; no built-in rotation job):
  - Rotating `ICPE_JWT_SECRET` invalidates active sessions (plan brief re-authentication window).
  - Rotating `ICPE_CREDENTIAL_ENCRYPTION_KEY` requires re-encrypting `site_integrations.encrypted_credentials` and `ai_providers.encrypted_credentials` using `MultiFernet` or a controlled re-encryption script before removing the old key.

---

## 5. PostgreSQL Row-Level Security (RLS) & Database Privilege Model

- **Code-Enforced Today:** Migration `0003_rls_and_mcp` enables RLS (`ENABLE ROW LEVEL SECURITY`) with `COALESCE(current_setting('app.tenant_id', true), '')` fail-closed policies on tenant-scoped tables, and verifies/restricts `icpe_mcp_readonly` against `encrypted_credentials`.
- **Important PostgreSQL Table-Owner Bypass Caveat:**
  - Migration `0003_rls_and_mcp` uses `ENABLE ROW LEVEL SECURITY` without `FORCE ROW LEVEL SECURITY`.
  - In PostgreSQL, **table owners (the role that creates the tables via Alembic) and any `SUPERUSER` or `BYPASSRLS` role automatically bypass `ENABLE ROW LEVEL SECURITY` policies**.
  - **Operator Requirement Before Production Launch:**
    1. Run Alembic schema migrations under a dedicated migration/owner role.
    2. Configure the runtime FastAPI `DATABASE_URL` with a **separate non-owner PostgreSQL role** created with `NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`, granted only `SELECT, INSERT, UPDATE, DELETE` (plus sequence `USAGE`) on application tables — OR evaluate adding `FORCE ROW LEVEL SECURITY` in a dedicated migration (ensuring Alembic/maintenance jobs explicitly handle `app.tenant_id` or `BYPASSRLS`).
    3. Verify with an automated integration check that runtime queries fail closed (`0 rows`) when `app.tenant_id` is unset.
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
- **Release Procedure:**
  1. Take a verified `pg_dump` snapshot before any schema change.
  2. Inspect pending SQL cleanly via `uv run alembic upgrade head --sql`.
  3. Run `uv run alembic upgrade head` using the migration role and verify `uv run alembic current` outputs the expected `(head)`.
- **Rollback Procedure:**
  - If an application regression occurs without incompatible schema drops, roll back the application container first.
  - Only run `uv run alembic downgrade <prev_revision>` if no destructive data drop occurred, or restore from the pre-migration `pg_dump` snapshot when reverting data-bearing migrations.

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
3. Validate production environment variables (`ICPE_ENV=production`, `ICPE_AUTH_MODE=bearer_jwt`, `ICPE_JWT_SECRET`, `ICPE_CREDENTIAL_ENCRYPTION_KEY`, `ICPE_CORS_ORIGINS`, non-owner runtime `DATABASE_URL`, `REDIS_URL`).
4. Run `uv run alembic upgrade head` under the migration role.
5. Start FastAPI (`uvicorn icpe.main:app`) and TanStack Start / Nitro server (`node .output/server/index.mjs`).
6. Verify `GET /api/v1/health/live` and `GET /api/v1/health/ready` return `200 OK`, Bearer auth rejects unauthenticated `/api/v1/sites` calls (`401`), and authenticated UI smoke checks succeed with zero console errors.
7. **Recovery:** On failed rollout, halt traffic, restore application build (and DB backup or targeted `alembic downgrade` if needed), and re-verify `/api/v1/health/ready` and RLS enforcement.

# ADR-005: Internal Authentication & Authorization Architecture

- **Status:** Proposed (Architecture Approved in Principle; Open Product Decisions Listed in Section 16)
- **Revision:** v2 (2026-12-01 — Post-Architecture & Security Review Hardening)
- **Date:** 2026-12-01
- **Deciders:** Product Owner, Engineering Manager / Chief Architect
- **Scope:** V1 Internal Authentication (`AuthN`), Role-Based Access Control (`AuthZ`), TanStack Start Session Boundary, PostgreSQL RLS Enforcement, Key Management
- **Related Records:** Extends [`ADR-002`](ADR-002-backend-multitenancy.md); preserves [`ADR-001`](ADR-001-frontend-stack.md) (TanStack Start frontend), [`ADR-003`](ADR-003-rankmath-metadata.md), and [`ADR-004`](ADR-004-multi-provider-ai-architecture.md)

---

## Revision History

- **v2 (2026-12-01):** Incorporated independent architecture and security review findings:
  1. Explicitly separated TanStack Start browser SPA requests, SSR loaders, `createServerFn`, and reverse-proxy/BFF boundaries, defining a client-hydrated session model that never expects browser-memory tokens during SSR.
  2. Defined mandatory `get_tenant_db` (`SET LOCAL app.current_tenant_id`) vs pre-tenant `get_auth_db` isolation, 4 separated PostgreSQL DB privilege roles, fail-closed semantics, and real `NOBYPASSRLS` runtime integration tests.
  3. Added multi-tab refresh coordination (`navigator.locks` + `BroadcastChannel`) and bounded rotated-grace handling (`409` sync vs `family_id` replay revocation) to prevent false-positive session lockouts.
  4. Adjusted Argon2id defaults to constrained-container-safe OWASP baselines (`19 MiB` / `46 MiB` configurable, no unmeasured benchmark claims) with `asyncio.Semaphore` concurrency caps and rate-limit protections.
  5. Clarified bounded cache staleness (`<= 30s` max on standard reads, zero-staleness DB check on admin/security mutations) and Redis-unavailable fallback semantics.
  6. Disabled public self-service password recovery until a real delivery provider is integrated and specified an audited operator CLI password reset procedure.
  7. Marked the 4-role RBAC permission matrix explicitly as **Proposed — Pending Product Owner Approval**.
  8. Made same-origin HTTPS proxy, trusted proxy header forwarding (`forwarded-allow-ips`), CORS, and cookie scope assumptions explicit.

---

## 1. Context, Decision Classification & Approved Product Constraints

The Product Owner has approved building **V1 authentication and authorization internally inside the FastAPI Modular Monolith**, backed by PostgreSQL (and optional Redis), without introducing Keycloak or an external Identity Provider, while preserving the **TanStack Start + React + TypeScript** frontend (`ADR-001`, no Next.js migration).

To prevent treating recommendations or assumptions as settled policy, ADR-005 classifies every design aspect below:

| Classification | Items Covered in This ADR |
| --- | --- |
| **Approved Decisions (Fixed)** | Internal FastAPI authentication in V1; no Keycloak/external OIDC server in V1; retain TanStack Start frontend (no Next.js); zero `localStorage`/`sessionStorage` refresh tokens; never trust client-supplied `tenant_id` in production; fail-closed production config. |
| **Architectural Recommendations (Proposed Blueprint)** | Client-hydrated in-memory access JWT + `HttpOnly` refresh cookie (`Path=/api/v1/auth`); `Origin` + `X-CSRF-Token`; Argon2id with bounded semaphore; `navigator.locks` + `5s` rotated-grace `409`; `icpe_app_runtime` + `icpe_auth_lookup` DB role separation; `PasswordResetNotifier` feature flag. |
| **Deployment Assumptions (Must Hold in Production)** | Single HTTPS origin routing `/` to TanStack Start Nitro and `/api/*` to FastAPI (`SameSite=Lax` cookie compatibility); trusted reverse proxy CIDR pinned in Uvicorn `--forwarded-allow-ips`; target container Argon2id memory/CPU benchmarked prior to sizing. |
| **Unresolved Product Owner Decisions** | JWT signing algorithm (`EdDSA` vs `HS256`); exact token lifetimes; V1 CLI-only reset vs SMTP priority; invite-only onboarding confirmation; final RBAC permission matrix sign-off (`Section 10` & `Section 16.2`). |

---

## 2. Current Implementation vs. Proposed Design

The table below separates what exists in the repository at `6d9c86d` (`origin/main`) from what ADR-005 proposes to implement. **The current JWT handling in `auth.py` is explicitly NOT production-ready.**

| Area | Current Implementation (`origin/main`) | Security / Completeness Gap Today | Proposed ADR-005 Target |
| --- | --- | --- | --- |
| **User & Membership Schema** | Only `tenants` exists ([`models.py`](../../backend/src/icpe/db/models.py#L32-L40)). | No user identities, password hashes, tenant memberships, or sessions. | `users`, `tenant_memberships`, `refresh_tokens`, `password_reset_tokens`, `auth_security_events`, `external_identities`. |
| **JWT & Auth Dependency** | [`get_tenant_context`](../../backend/src/icpe/security/auth.py#L23-L82) decodes HS256 JWT or accepts `X-Tenant-Id` in `dev_header`. | Missing `iss`, `aud`, `nbf`, `tv`, `jti`, required `exp` validation, pinned alg allowlist, active user check, and active DB membership verification. | Full claim validation + `token_version` + authoritative `User`/`Tenant`/`TenantMembership` check; `dev_header` blocked in `production`. |
| **Password Security** | Not implemented (no Argon2 dependency in [`pyproject.toml`](../../backend/pyproject.toml)). | No native credential login or lockout protection. | OWASP `Argon2id` + `asyncio.Semaphore` concurrency cap + rate limiting + lockout backoff. |
| **Session & Token Rotation** | No `/auth/*` endpoints; static tokens cannot be revoked. | Compromised or logged-out tokens stay valid until expiry; no refresh flow. | `15m` access JWT + opaque single-use rotating refresh cookie with family replay revocation + multi-tab lock. |
| **RBAC Enforcement** | `TenantContext.role` exists ([`auth.py`](../../backend/src/icpe/security/auth.py#L20)) but **zero routes check `ctx.role`**. | Any tenant token has unrestricted write/credential-update permissions. | Server-side `require_roles(...)` dependency on every endpoint (matrix pending PO sign-off). |
| **Frontend Session & SSR** | [`router.tsx`](../../src/router.tsx) creates per-request `QueryClient`; no SSR loaders (`NO_SSR_LOADERS_YET`); [`SiteContext.tsx`](../../src/features/keywords/SiteContext.tsx#L44-L54) gates queries on `useHydrated()`; [`icpeClient.ts`](../../src/lib/api/icpeClient.ts#L44-L63) sends no `Authorization`. | All domain calls receive `401` when `ICPE_AUTH_MODE=bearer_jwt`; `401` is not separated from health fallback. | Client-hydrated auth flow (`AuthProvider` + in-memory access token + `HttpOnly` refresh cookie + CSRF + `401` sign-in boundary). |
| **PostgreSQL RLS** | [`0003_rls_and_mcp_hardening.py`](../../backend/alembic/versions/0003_rls_and_mcp_hardening.py) enables `FOR SELECT` RLS on `app.current_tenant_id`; [`session.py`](../../backend/src/icpe/db/session.py#L51-L54) never sets `SET LOCAL`. | Table-owner connections bypass RLS; non-owner runtime connections would get `0` rows; writes lack `WITH CHECK`; `test_postgres_rls_and_mcp.py` uses an ad-hoc `icpe_test_ro` role on `sites` only. | Mandatory `get_tenant_db` (`set_config(..., true)`), separated DB roles (`icpe_migrator`, `icpe_app_runtime`, `icpe_auth_lookup`, `icpe_mcp_readonly`), `FOR ALL` RLS in migration `0004`. |

---

## 3. Authentication Architecture & TanStack Start SSR Boundary

### 3.1 Explicit Request Path Distinction

| Layer / Mechanism | Where Code Executes | Access to Browser Memory Token? | Access to HTTP `Cookie` Header? | Role in ADR-005 V1 Session Model |
| --- | --- | --- | --- | --- |
| **Browser SPA Fetch (`icpeClient.ts`)** | Browser React runtime (post-hydration) | **Yes** (reads volatile React memory `accessToken`) | **Only** when calling `/api/v1/auth/*` (`credentials: "include"`, path-scoped `icpe_refresh`) | Executes all authenticated data queries and mutations using `Authorization: Bearer <access_token>`. |
| **SSR Document Loaders (`loader` / `beforeLoad`)** | Nitro Node SSR server ([`server.ts`](../../src/server.ts)) | **No** (browser JS memory does not exist on server) | Yes, on initial page HTTP request | **Renders public RTL app shell only (no tenant-private data prefetched during SSR in V1).** Protected data loads post-hydration once `AuthProvider` holds a verified token. |
| **TanStack Start Server Functions (`createServerFn`)** | Nitro Node SSR server ([`start.ts`](../../src/start.ts), protected by `createCsrfMiddleware`) | **No** | Yes, on client-invoked server RPC | Not used for ICPE domain data in V1 (`AGENTS.md` keeps business logic in FastAPI). If added later, must forward `icpe_refresh` server-side or stay stateless/non-tenant. |
| **Same-Origin Reverse Proxy / BFF Edge** | Infrastructure edge (Nginx / Caddy / Cloud LB) | **No** | Terminates HTTPS and passes `/api/*` + `Cookie` + `Authorization` to FastAPI | Presents unified HTTPS origin (`https://<app-domain>`) for `/` (Nitro) and `/api/*` (FastAPI). |

### 3.2 Selected Session Boundary & Security Implications

**Selected Boundary (`Client-Hydrated In-Memory Access JWT + HttpOnly Refresh Cookie`):**
- Consistent with [`router.tsx`](../../src/router.tsx) and [`SiteContext.tsx`](../../src/features/keywords/SiteContext.tsx) (`useHydrated()`), SSR renders **zero tenant-specific business data** into initial HTML or dehydrated `QueryClient` payloads.
- Immediately after browser hydration, `AuthProvider` checks its volatile memory `accessToken`; if absent (e.g., fresh tab or page reload), it performs a coordinated single-flight `POST /api/v1/auth/refresh` (sending the `HttpOnly` `icpe_refresh` cookie + `X-CSRF-Token`).
  - **200 OK:** Stores short-lived `accessToken` in JS memory only and mounts authenticated `SiteProvider` queries.
  - **401 Unauthorized:** Redirects/renders the `/login` view (never silently disguising `401` as empty live data or `DemoBadge` mode).
- **Security Implications & Trade-Offs:**
  1. *Zero SSR token-leakage risk:* Because SSR does not call authenticated FastAPI endpoints or dehydrate tenant records, per-request HTML responses never serialize user JWTs or cross-tenant data into `<script>` hydration JSON.
  2. *XSS resistance:* A DOM XSS script cannot read `icpe_refresh` (`HttpOnly`) and cannot extract credentials from `localStorage`/`sessionStorage` (unused). Compromise is bounded to in-page calls during the `15m` access token window until logout/rotation.
  3. *SSR Prefetch Limitation:* Authenticated views render a brief RTL skeleton during the initial `/auth/refresh` round-trip (~20–80ms on same-origin). **Future SSR Evolution:** If future routes require server-rendered private data in `loader()`, those loaders must call FastAPI server-to-server using an incoming `HttpOnly` session cookie (never embedding tokens into dehydrated client HTML).

```mermaid
flowchart TD
    Browser["Browser Client (TanStack Start SPA)"]
    Locks["Web Locks + BroadcastChannel Coordinator"]
    Mem["JS Memory Only: access_token + csrf_token (No localStorage)"]
    Cookie["HttpOnly Secure SameSite=Lax Cookie: icpe_refresh (Path=/api/v1/auth)"]
    Proxy["Same-Origin HTTPS Reverse Proxy (app.example.com)"]
    Nitro["TanStack Start Nitro SSR (Public App Shell Only, /)"]
    AuthAPI["FastAPI Auth Router (/api/v1/auth/*)"]
    DomainAPI["FastAPI Domain APIs (/api/v1/*)"]
    AuthDB["get_auth_db -> icpe_auth_lookup (Pre-Tenant Auth Tables Only)"]
    TenantDB["get_tenant_db -> icpe_app_runtime (SET LOCAL app.current_tenant_id)"]
    Redis["Redis 7 (Rate Limits & Optional Short-TTL Cache)"]

    Browser -->|Page Load| Proxy
    Proxy -->|/| Nitro
    Nitro -->|Unauthenticated RTL Shell HTML| Browser
    Browser -->|Post-Hydration Refresh| Locks
    Locks -->|Cookie + X-CSRF-Token + Origin| Proxy
    Proxy -->|/api/v1/auth/*| AuthAPI
    AuthAPI --> AuthDB
    AuthAPI --> Redis
    AuthAPI -->|access_token + csrf_token JSON + Set-Cookie| Mem
    AuthAPI -->|Rotated HttpOnly Cookie| Cookie
    Mem -->|Authorization: Bearer access_token| DomainAPI
    DomainAPI -->|Verify JWT + Active Membership + RBAC| AuthDB
    DomainAPI -->|Scoped Session| TenantDB
```

---

## 4. Proposed Database Schema & Relationships

New authentication entities reuse [`models.py`](../../backend/src/icpe/db/models.py) ID/mixin conventions (`new_id("<prefix>")`, `String(64)` PKs, `TimestampMixin`, timezone-aware UTC timestamps).

```mermaid
erDiagram
    tenants ||--o{ tenant_memberships : "has members"
    users ||--o{ tenant_memberships : "belongs to"
    users ||--o{ refresh_tokens : "owns sessions"
    tenants ||--o{ refresh_tokens : "scopes session"
    users ||--o{ password_reset_tokens : "recovery tokens"
    users ||--o{ external_identities : "future IdP links"
    refresh_tokens ||--o| refresh_tokens : "parent_token_id"

    tenants {
        string id PK
        string name
        string status
    }
    users {
        string id PK
        string email UK
        string display_name
        string password_hash
        string status
        boolean is_platform_admin
        boolean must_change_password
        int token_version
        int failed_login_attempts
        datetime locked_until
        datetime password_changed_at
        datetime last_login_at
    }
    tenant_memberships {
        string id PK
        string user_id FK
        string tenant_id FK
        string role
        string status
        boolean is_default
        string invited_by
    }
    refresh_tokens {
        string id PK
        string user_id FK
        string tenant_id FK
        string family_id
        string token_hash UK
        string parent_token_id FK
        string replaced_by_token_id
        datetime family_created_at
        datetime expires_at
        datetime revoked_at
        string revoke_reason
        datetime grace_used_at
        string ip_prefix
        string user_agent_hash
    }
    password_reset_tokens {
        string id PK
        string user_id FK
        string token_hash UK
        datetime expires_at
        datetime used_at
    }
    auth_security_events {
        string id PK
        string event_type
        string tenant_id
        string user_id
        string email_hash
        string ip_prefix
        json details_json
        datetime created_at
    }
    external_identities {
        string id PK
        string user_id FK
        string provider
        string external_subject
    }
```

### Key Schema Constraints
- **`users.email`:** Trimmed + lowercased (`CREATE UNIQUE INDEX uq_users_email_lower ON users (lower(email))`). `password_hash` (`Text`, nullable strictly for future external-IdP-only links) is never serialized in Pydantic read schemas.
- **`tenant_memberships`:** `UniqueConstraint("user_id", "tenant_id")`; `role IN ('owner', 'admin', 'editor', 'viewer')`; `status IN ('active', 'invited', 'suspended')`. Only `active` memberships can resolve `TenantContext`.
- **`refresh_tokens`:** Stores only `token_hash` (`SHA-256` hex digest of the opaque secret), `family_id`, `family_created_at` (for hard absolute session cap), `parent_token_id`, `replaced_by_token_id`, `revoked_at`, `revoke_reason` (`rotated | logout | logout_all | password_reset | reuse_detected | membership_revoked`), and `grace_used_at` (prevents repeating a concurrency grace response).
- **`auth_security_events`:** Records pre-tenant or cross-tenant security telemetry (failed logins, account lockouts, operator password resets, refresh reuse detection) with hashed email (`email_hash`) and truncated IP prefix, without fabricating a `tenant_id` when authentication failed before tenant resolution.

---

## 5. Password Hashing, Concurrency Limits & Password Recovery

### 5.1 Argon2id Resource Protection (Constrained Environments)
- **Constraint Check:** ICPE development containers run tightly sized memory limits (e.g., `512m` PostgreSQL and `128m` Redis in [`docker-compose.dev.yml`](../../docker-compose.dev.yml)). Using `64 MiB` Argon2id per concurrent login request without concurrency bounds allows just `8–16` simultaneous login requests to exhaust `512 MiB–1 GiB` of API container RAM (OOM DoS).
- **Selected Policy (Configurable & Benchmarked Before Launch):**
  - Use **OWASP-compliant Argon2id baseline (`pwdlib[argon2]` / `argon2-cffi`)**: default `memory_cost = 19456 KiB` (`19 MiB`), `time_cost = 2`, `parallelism = 1` (or `47104 KiB` / `time_cost = 1` where RAM permits), exposed via settings (`ICPE_ARGON2_MEMORY_KIB`, `ICPE_ARGON2_TIME_COST`, `ICPE_ARGON2_PARALLELISM`).
  - **No Unmeasured Benchmark Assumption:** Hashing latency (`ms`) and peak RSS **must be measured directly** on the target production worker hardware before launch; parameters are tuned only after empirical measurement.
- **Exhaustion & Event-Loop Protections:**
  1. **Bounded Executor + Semaphore:** Execute Argon2id hash/verify inside a dedicated small `ThreadPoolExecutor` guarded by an explicit `asyncio.Semaphore(ICPE_PASSWORD_HASH_MAX_CONCURRENCY)` (e.g., `2`–`4` concurrent hashes per worker process -> deterministic memory ceiling of `~38–76 MiB` at `19 MiB` per slot, preventing event-loop blocking and OOM). Reject excess queued requests cleanly (`503 Retry-After` or bounded wait timeout).
  2. **Input Length Limit:** Validate `12 <= len(password) <= 128` **before** invoking Argon2id to block multi-kilobyte hashing DoS.
  3. **Fast Pre-Hash Rate Limiting & Progressive Lockout:** Enforce per-IP + per-normalized-email rate limits (`429 Too Many Requests`) **before** invoking Argon2id, plus progressive DB account lockout (`failed_login_attempts` / `locked_until`, e.g., `5` failures -> `5m`, `10` -> `30m`). When email is unknown, perform one dummy Argon2id verify (still respecting rate limit & semaphore) to reduce timing user-enumeration while bounded by rate limits.

### 5.2 Password Recovery Policy (Public Self-Service Disabled in V1)
- **No Unbacked Public Reset Flow:** Because ICPE V1 does not yet configure an SMTP or transactional email delivery provider, **public self-service password recovery endpoints (`/api/v1/auth/password/forgot` and `/api/v1/auth/password/reset`) MUST remain disabled by default** (`ICPE_PASSWORD_RECOVERY_ENABLED=false` returning `501 Not Implemented`, with no "Forgot password?" self-reset trigger in UI) until a real `PasswordResetNotifier` transport is wired, configured, and tested.
- **Operator CLI Password Reset Procedure (`icpe auth reset-password`):**
  1. Authorized infrastructure operator runs `uv run python -m icpe.cli auth reset-password --email <user_email> --operator <admin_id> --reason <ticket_ref>`.
  2. Prompts for password interactively via `getpass` (or `--password-file` / masked stdin — **never** `--password` CLI argument so secrets do not leak into shell history or `ps`).
  3. Enforces password policy (`>= 12` chars), hashes via Argon2id, updates `users.password_hash` and `password_changed_at`, optionally sets `must_change_password=True`, **increments `users.token_version`**, and **revokes all active `refresh_tokens`** for that user in one transaction.
  4. Writes a redacted audit record (`event_type="auth.password.operator_reset"`, storing `operator`, `target_user_id`, `reason`, `timestamp` — never passwords or hashes) to `auth_security_events`.
- **Authenticated Self-Service Password Change (`POST /api/v1/auth/password/change`):** Enabled for logged-in users; verifies `current_password`, enforces `new_password != current_password`, updates hash, bumps `token_version`, revokes all refresh tokens for `user_id`, and rotates current session if requested or requires fresh login.
- **Future Email-Backed Reset (`PasswordResetNotifier`):** Once an email provider is added and enabled, `/forgot` stores only `sha256(secrets.token_urlsafe(32))` with `15m` TTL in `password_reset_tokens`, returns uniform `202 Accepted` (anti-enumeration), never echoes tokens in HTTP/logs, and sends via `PasswordResetNotifier`.

---

## 6. JWT Access-Token Lifecycle, Validation & Revocation Staleness

### 6.1 Access Token Claims & Validation Rules
Required claims: `iss`, `aud`, `sub` (`user.id`), `tenant_id`, `role`, `tv` (`users.token_version`), `jti`, `iat`, `nbf`, `exp` (`15m` proposed TTL), `idp` (`"internal"`).

Every `bearer_jwt` request MUST validate:
1. Header has pinned `alg` matching `settings.icpe_jwt_algorithm` (`EdDSA` or `HS256` — **never** `"none"`, never mixing asymmetric/symmetric keys) and resolves signing/verification key via `kid`.
2. Signature, `exp`, `nbf`, `iat`, `iss == settings.icpe_jwt_issuer`, `aud == settings.icpe_jwt_audience` (`leeway <= 15s`), and non-empty `sub`, `tenant_id`, `tv`, `jti`.
3. Client-supplied `X-Tenant-Id` and body `tenant_id` are **completely ignored** in `bearer_jwt` mode.

### 6.2 Revocation & Cache Consistency Boundary
ADR-005 explicitly rejects claiming "instant revocation" if an un-invalidated cache permits stale reads. The exact consistency contract is:

1. **Authoritative Lookup vs. Bounded Cache Staleness:**
   - Every authenticated request resolves `(user.status, user.token_version, tenant.status, membership.status, membership.role)`.
   - **High-Privilege / Security Endpoints (`owner`/`admin` mutations, `/sites/*/integrations/*`, `/ai/providers*`, `/tenants/members*`, `/auth/password/change`, `/auth/logout-all`, `/auth/switch-tenant`):** MUST **bypass Redis cache and query PostgreSQL authoritatively** inside the request (`0s` staleness on revocation, suspension, password reset, or role downgrade).
   - **Standard Read/Editor Endpoints:** May optionally read from a Redis authorization cache (`authz:<user_id>:<tenant_id>`) with a strict hard TTL cap of **`<= 30 seconds`** (or `0s` / no cache initially in low-QPS V1 if PostgreSQL pool headroom allows).
   - **Explicit Staleness Disclosure:** When Redis caching (`<= 30s` TTL) is enabled on standard endpoints, a role downgrade or account disable can remain accepted on cached standard read/editor requests for **at most `30 seconds`** if explicit Redis cache invalidation fails or races. When zero-staleness revocation is required across all endpoints, disable the positive auth cache (`ICPE_AUTH_CACHE_TTL_SECONDS=0`) and verify `(user_id, tenant_id, tv)` directly against indexed PostgreSQL PK/unique constraints.
2. **Cache Invalidation & Redis Failure Behavior:**
   - Any revocation action (logout-all, password change/reset, user suspend/disable, membership role change/removal, refresh reuse detection) **writes first to PostgreSQL** (`token_version += 1` / `membership.status` / `revoked_at`), commits, and then attempts `DEL authz:<user_id>:*` in Redis.
   - **If Redis is unreachable or `DEL` fails:**
     - Auth verification (`get_tenant_context`) **bypasses cache and queries PostgreSQL directly** (fail-closed on DB errors; resilient against Redis outage without falling back to unverified stale JWT claims).
     - Cache invalidation errors are logged cleanly without secrets; if positive caching was active when Redis became write-impaired or unreachable, skipping broken Redis reads avoids serving stale entries (`503` on `/health/ready` also stops load-balancer routing to degraded pods).
     - Rate limiting: `/login` degrades to PostgreSQL `failed_login_attempts` / `locked_until`; `/auth/password/*` fails closed (`503`) if Redis rate-limiter is unavailable.

---

## 7. Refresh-Token Rotation & Multi-Tab Concurrency

### 7.1 Frontend Coordination (Zero `localStorage`)
Simultaneous API `401`s or multiple open browser tabs loading concurrently must not trigger duplicate competing refresh calls:
1. **In-Tab Single-Flight Promise:** `icpeClient.ts` caches `activeRefreshPromise` while a `/api/v1/auth/refresh` request is running; concurrent callers in the same tab await that single promise.
2. **Cross-Tab Web Lock + `BroadcastChannel`:** Before issuing `POST /api/v1/auth/refresh`, the client acquires `navigator.locks.request("icpe-auth-refresh", ...)` (when available) and checks a short timestamped `BroadcastChannel("icpe-auth")` sync (`ACCESS_TOKEN_REFRESHED` carrying the ephemeral access token or trigger to re-read/coordinate cleanly without writing any refresh token to `localStorage` or `sessionStorage`). Once Tab A completes rotation, Tab B receives the updated access state cleanly without re-sending the stale pre-rotation cookie.

### 7.2 Backend Concurrent Retry vs. Replay Attack Distinction
Even with client-side coordination, network retries or browsers without `navigator.locks` can deliver two simultaneous `/auth/refresh` requests carrying the same pre-rotation `icpe_refresh` cookie. FastAPI handles this transactionally without revoking valid sessions OR opening replay holes:

1. **Row Lock:** `POST /api/v1/auth/refresh` queries `SELECT ... FROM refresh_tokens WHERE token_hash = :hash FOR UPDATE`.
2. **Case A — Unrevoked & Valid (`revoked_at IS NULL` and `expires_at > now()` and `family_created_at + 30d > now()`):**
   - Set `revoked_at = now()`, `revoke_reason = 'rotated'`, insert child token in same `family_id`, commit, return `200 OK` + new `access_token` + new `icpe_refresh` cookie.
3. **Case B — Legitimate Concurrent Race Window (Distinguished Retry):**
   - Condition: `revoked_at IS NOT NULL` AND `revoke_reason == 'rotated'` AND `revoked_at >= now() - interval '5 seconds'` AND `grace_used_at IS NULL` AND the `replaced_by_token_id` child is still unrevoked (`revoked_at IS NULL`) AND requester's `ip_prefix` / `user_agent_hash` matches the session baseline.
   - Action: Atomically set `grace_used_at = now()` on the parent token, **do NOT revoke `family_id`**, **do NOT re-issue the parent secret or branch a second token chain**, and return **`409 Conflict` (`code: "refresh_race_retry"`)** instructing the tab to re-sync via `BroadcastChannel` or retry once after re-reading updated cookies (if its browser cookie jar already received the `200` `Set-Cookie` from Tab A!). Because browsers update the `HttpOnly` cookie jar on Tab A's response, Tab B retrying once sends the **new rotated cookie** and succeeds cleanly without creating duplicate refresh tokens!
4. **Case C — Replay / Theft Attack:**
   - Condition: `revoked_at IS NOT NULL` AND (`revoke_reason != 'rotated'` OR `revoked_at < now() - interval '5 seconds'` OR `grace_used_at IS NOT NULL` OR child already revoked).
   - Action: **Revoke every active token in `family_id`** (`revoke_reason = 'reuse_detected'`), increment `users.token_version`, emit high-severity `auth.refresh_reuse_detected` security event, clear cookies, and return **`401 Unauthorized`**.

```mermaid
sequenceDiagram
    participant T1 as Tab 1
    participant T2 as Tab 2 (Same Browser)
    participant API as FastAPI /auth/refresh
    participant DB as PostgreSQL (FOR UPDATE)

    par Concurrent Refresh Without Lock (Worst Case)
        T1->>API: POST /auth/refresh (Cookie: rt_old)
        T2->>API: POST /auth/refresh (Cookie: rt_old)
    end
    API->>DB: T1 acquires FOR UPDATE on rt_old (unrevoked)
    DB-->>API: Rotate rt_old -> rt_new (revoke_reason='rotated')
    API-->>T1: 200 OK + Set-Cookie: rt_new + access_token
    API->>DB: T2 acquires FOR UPDATE on rt_old (revoked 50ms ago, reason='rotated', grace_used_at=NULL)
    DB-->>API: Mark grace_used_at=now(); keep rt_new intact!
    API-->>T2: 409 Conflict (refresh_race_retry)
    T2->>API: Retry /auth/refresh (Browser now sends Cookie: rt_new) OR receive token via BroadcastChannel
    API->>DB: Validate rt_new -> 200 OK (Session preserved!)
```

---

## 8. Authentication API Contracts (`/api/v1/auth` & `/api/v1/tenants`)

| Method & Path | Auth & CSRF Controls | Request | Success Response & Cookies | Failure Responses |
| --- | --- | --- | --- | --- |
| `POST /api/v1/auth/login` | Anonymous; rate-limited + Origin check recommended | `{ email, password, tenant_id?: str }` | `200 OK`: `{ access_token, expires_in, csrf_token, user, active_tenant, memberships[] }` + `Set-Cookie: icpe_refresh` | `401` generic invalid creds, `403` disabled/locked/no membership, `429` rate limit |
| `POST /api/v1/auth/refresh` | `icpe_refresh` Cookie + `X-CSRF-Token` + `Origin`/`Referer` | Empty body | `200 OK`: `{ access_token, expires_in, csrf_token }` + rotated `icpe_refresh` cookie | `401` invalid/expired/replayed, `403` CSRF/Origin mismatch, `409` bounded concurrent race retry |
| `POST /api/v1/auth/logout` | `icpe_refresh` Cookie + `X-CSRF-Token` + `Origin`/`Referer` | Empty body | `204 No Content` + expire cookies | `403` CSRF/Origin mismatch |
| `POST /api/v1/auth/logout-all` | Bearer JWT (+ optional cookie clear) | Empty body | `204 No Content` (revokes all user refresh families & increments `token_version`) | `401` |
| `GET /api/v1/auth/me` | Bearer JWT | — | `200 OK`: `{ user, active_tenant, memberships[] }` | `401` |
| `POST /api/v1/auth/switch-tenant` | Bearer JWT + `icpe_refresh` Cookie + `X-CSRF-Token` + DB check | `{ tenant_id }` | `200 OK`: new scoped `{ access_token, active_tenant, csrf_token }` + rotated `icpe_refresh` | `401`, `403` no active membership in `tenant_id` |
| `POST /api/v1/auth/password/change` | Bearer JWT (authoritative DB check) | `{ current_password, new_password }` | `204 No Content` (bumps `token_version`, revokes all refresh families) | `401`, `422` weak password |
| `POST /api/v1/auth/password/forgot` | Anonymous (Feature-flagged; **Disabled in V1** unless email transport set) | `{ email }` | `501 Not Implemented` when disabled (`202` anti-enumeration when enabled) | `429`, `501` |
| `POST /api/v1/auth/password/reset` | Anonymous (Feature-flagged; **Disabled in V1**) | `{ token, new_password }` | `501 Not Implemented` when disabled (`204` when enabled) | `400`/`422`, `501` |
| `GET/POST/PATCH/DELETE /api/v1/tenants/members` | Bearer JWT (`owner` / `admin`, DB check) | Invite/create, role update, revoke | `200`/`201`/`204` scoped to `ctx.tenant_id` | `401`, `403`, `409` last-owner protection |

---

## 9. Authorization & Server-Side RBAC Permission Matrix *(PROPOSED — PENDING PO APPROVAL)*

> [!IMPORTANT]
> **Approval Boundary:** The four-role model and endpoint permission assignments below are **proposed engineering recommendations**, NOT yet an approved product decision. Product Owner review and approval are required (`Section 16.2`) before implementing `AUTH-04`.

### Proposed Roles
- **`owner`:** Full tenant administration, member & `owner`/`admin` role governance (cannot remove/demote last active `owner`), credentials, AI provider budgets, SEO operations.
- **`admin`:** Manages sites, integration credentials, AI providers/models/routing rules, sync/analysis, SEO workflows, and `editor`/`viewer` memberships.
- **`editor`:** Day-to-day SEO operations (`sync`, `inventory`, `keywords`, `mappings`, `intent`, `clusters`, `intelligence/analyze`, `recommendations/decide`, `ai/evaluations`).
- **`viewer`:** Read-only access across SEO dashboards/data (`GET` only; denied credential/AI config reads and denied mutating/costly triggers).

### Proposed Permission Matrix (`require_roles(...)`)

| Endpoint Group | `owner` | `admin` | `editor` | `viewer` | Unauthenticated |
| --- | --- | --- | --- | --- | --- |
| `/api/v1/health`, `/health/live`, `/health/ready` | Allow | Allow | Allow | Allow | Allow |
| `/api/v1/auth/me`, `/logout-all`, `/switch-tenant`, `/password/change` | Allow | Allow | Allow | Allow | Deny (`401`) |
| `GET/POST/PATCH/DELETE /api/v1/tenants/members` (non-owner edits) | Allow | Allow | Deny (`403`) | Deny (`403`) | Deny (`401`) |
| Promote/Demote/Remove `owner` role | Allow | Deny (`403`) | Deny (`403`) | Deny (`403`) | Deny (`401`) |
| `GET /api/v1/sites`, `/sites/{id}` | Allow | Allow | Allow | Allow | Deny (`401`) |
| `POST/PATCH /sites*`, `PUT /sites/{id}/integrations/{wordpress\|rankmath\|gsc}` | Allow | Allow | Deny (`403`) | Deny (`403`) | Deny (`401`) |
| `POST /sites/{id}/sync` / `POST .../intelligence/analyze` | Allow | Allow | Allow *(PO confirm)* | Deny (`403`) | Deny (`401`) |
| `GET` inventory, keywords, mappings, intent, clusters, intelligence, sync history | Allow | Allow | Allow | Allow | Deny (`401`) |
| `POST/PATCH` keywords, mappings, intent overrides, clusters, recommendations | Allow | Allow | Allow | Deny (`403`) | Deny (`401`) |
| `GET /api/v1/ai/capabilities`, `/ai/models` | Allow | Allow | Allow | Allow *(PO confirm)* | Deny (`401`) |
| `GET/POST/PATCH /api/v1/ai/{providers\|task-profiles\|routing-rules\|fallback-rules\|logs\|audit-logs\|usage}` | Allow | Allow | Deny (`403`) | Deny (`403`) | Deny (`401`) |
| `POST /api/v1/ai/evaluations` | Allow | Allow | Allow | Deny (`403`) | Deny (`401`) |

---

## 10. Initial Administrator Provisioning

- Migrations (`alembic upgrade head`) never insert hardcoded admin credentials.
- Provisioning occurs via idempotent CLI (`uv run python -m icpe.cli auth bootstrap-admin --email ... --tenant-id ... --tenant-name ...`) prompting via masked `getpass` / stdin / `--password-file` (never CLI flags, never logged), creating the root `Tenant`, `User`, and active `TenantMembership(role="owner", is_default=True)` atomically. Refuses weak passwords (`< 12` chars) and refuses resetting existing owners without explicit `--ensure`/error guard.

---

## 11. Tenant Isolation & PostgreSQL RLS Enforcement

### 11.1 Session & Dependency Design (Closing the `0003` Gap)
1. **Auth Lookup Session (`get_auth_db`):** Used exclusively by `/api/v1/auth/*`, `/api/v1/tenants/members*` lookup, and `get_tenant_context` **before** a verified `tenant_id` exists. Connects with **`icpe_auth_lookup`**, which holds strictly scoped grants on `users`, `tenants`, `tenant_memberships`, `refresh_tokens`, `password_reset_tokens`, and `auth_security_events` — **no grants on `sites`, `site_integrations`, `ai_providers`, `keywords`, `content_pages`, or other domain tables**.
2. **Tenant-Scoped Domain Session (`get_tenant_db`):** Mandatory dependency on **every** tenant-owned repository/router after `get_tenant_context` (or `require_roles`) completes. Connects with **`icpe_app_runtime`** and immediately sets transaction-local tenant scope:
   ```sql
   SELECT set_config('app.current_tenant_id', :tenant_id, true);
   ```
   - `is_local = true` guarantees PostgreSQL clears `app.current_tenant_id` on `COMMIT`/`ROLLBACK`, eliminating asyncpg connection-pool bleed.
   - **Fail-Closed Guard:** `get_tenant_db` refuses to yield a session if `ctx.tenant_id` is empty. Inside PostgreSQL, if `app.current_tenant_id` is missing/empty, `NULLIF(current_setting('app.current_tenant_id', true), '')` returns `NULL`, so `tenant_id = NULL` evaluates to `NULL` (`false`): **`SELECT`, `UPDATE`, and `DELETE` filter via `USING` and return/affect `0` rows**, while **`INSERT` whose row `tenant_id` does not equal `app.current_tenant_id` (or when `app.current_tenant_id` is missing/empty) and any `UPDATE` attempting to change an existing visible row's `tenant_id` to a disallowed tenant fail `WITH CHECK` (`42501`)**.

### 11.2 Separated PostgreSQL Privilege Roles

| DB Role | Attributes | Purpose | Table / Column Scope |
| --- | --- | --- | --- |
| **`icpe_migrator`** | Schema / table owner | Operationally scoped to `alembic upgrade/downgrade` DDL migrations | Table-owner privileges bypass PostgreSQL RLS (`ENABLE ROW LEVEL SECURITY`); therefore its credentials must **never** be used by FastAPI HTTP workers or routine data-access paths. |
| **`icpe_app_runtime`** | Non-owner, `NOSUPERUSER NOBYPASSRLS` | FastAPI domain queries via `get_tenant_db` | `SELECT, INSERT, UPDATE, DELETE` on tenant domain tables (strictly gated by `FOR ALL` RLS on `app.current_tenant_id`); **no** DDL, **no** access to `password_hash` / `password_reset_tokens`. |
| **`icpe_auth_lookup`** | Non-owner, `NOSUPERUSER NOBYPASSRLS` | AuthN, membership validation & CLI admin ops via `get_auth_db` | Scoped DML on `users`, `tenants`, `tenant_memberships`, `refresh_tokens`, `password_reset_tokens`, `auth_security_events` (and optional `tenant_memberships` RLS keyed on `app.current_user_id` during `/me`/`switch-tenant`); **zero access to `sites`, `site_integrations`, `ai_providers`, or SEO tables**. |
| **`icpe_mcp_readonly`** | Non-owner, `NOSUPERUSER NOBYPASSRLS`, `default_transaction_read_only = on` | Local Antigravity PG MCP diagnostics | Read-only non-credential columns on SEO/AI tables; `encrypted_credentials`, `users`, `refresh_tokens`, `password_reset_tokens`, `auth_security_events` completely revoked. |

### 11.3 Required `NOBYPASSRLS` Runtime Integration Tests *(Pending Implementation in `AUTH-01`/`AUTH-05`)*
Alembic migration `0004` upgrades all `0003` policies to **`FOR ALL`** (`USING` + `WITH CHECK`). Because `backend/tests/test_postgres_rls_and_mcp.py` currently covers only an ad-hoc `icpe_test_ro` role on `sites`, upgrading the test suite to execute against the **actual `icpe_app_runtime` role** is a mandatory gate in `AUTH-01`/`AUTH-05` (not yet implemented):
- Verify `SELECT`, `INSERT`, `UPDATE`, and `DELETE` fail closed across tenants when connected as `icpe_app_runtime`.
- Verify missing `app.current_tenant_id` yields `0` rows returned/affected on `SELECT`, `UPDATE`, and `DELETE` (`USING`), and raises `DBAPIError` (`42501`) on `INSERT` (`WITH CHECK`) as well as cross-tenant `UPDATE` attempts changing a visible row's `tenant_id` (`WITH CHECK`).
- Verify pooled sequential transactions (`t1` commit -> `t2` unset) retain zero stale `app.current_tenant_id`.
- Verify `icpe_auth_lookup` cannot `SELECT` from `sites`, `site_integrations`, or `ai_providers`, and `icpe_mcp_readonly` cannot query `users`, `refresh_tokens`, or `encrypted_credentials`.

---

## 12. Production Proxy Topology & Cookie Security

### Explicit Deployment Assumptions (Production)
1. **Same-Origin HTTPS Termination:** Production serves TanStack Start Nitro (`/`) and FastAPI (`/api/*`) behind a single HTTPS origin (e.g. `https://studio.example.com`, TLS 1.2+), with `VITE_ICPE_API_URL=/api/v1`. This avoids cross-site cookie restrictions and eliminates needing `SameSite=None`. *(If a split API subdomain is ever forced later, it requires revisiting `SameSite` + CORS + BFF routing in a dedicated ADR update.)*
2. **Trusted Proxy Headers:** FastAPI (`uvicorn`) accepts `ProxyHeadersMiddleware` / `--proxy-headers` **only** with `--forwarded-allow-ips` pinned strictly to the reverse proxy's private IP/CIDR (never `*`), preventing external spoofing of `X-Forwarded-For` (rate-limit bypass) or `X-Forwarded-Proto`.
3. **CORS & Allowed Origins:** `ICPE_CORS_ORIGINS` lists exact HTTPS origin(s) only (`allow_credentials=True`, explicit `allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "X-Request-Id"]`).
4. **Cookie Flags:** `icpe_refresh` sets `HttpOnly; Secure; SameSite=Lax; Path=/api/v1/auth` (`Secure` disabled only on explicit local `development`/`test` HTTP). `Path=/api/v1/auth` guarantees browsers never send the refresh cookie on SSR page loads or domain API requests.

---

## 13. Credential & Signing-Key Management

- **Strict Secret Isolation:** `ICPE_CREDENTIAL_ENCRYPTION_KEY` (Fernet) and JWT signing keys (`ICPE_JWT_SIGNING_KEY` / `ICPE_JWT_VERIFICATION_KEYS`) must be independent secrets. Production startup fails closed (`Settings.validate_production_security`) if weak, missing, default, or identical.
- **Key Rotation (`kid`):** Access JWTs include `kid` header referencing `ICPE_JWT_ACTIVE_KID`. `ICPE_JWT_VERIFICATION_KEYS` supports multiple active/retiring public keys (or HMAC keys) concurrently so `15m` access tokens rotate cleanly with zero downtime.
- **No Secret Leakage:** `hide_input_in_errors=True` and `repr=False` prevent secret values from appearing in Pydantic `ValidationError` outputs, HTTP error payloads, audit tables, or logs.

---

## 14. Threat Model & Required Automated Test Matrix

| Threat | Mitigation Summary | Required Verification Test |
| --- | --- | --- |
| Client-spoofed `tenant_id` header/body | Ignore `X-Tenant-Id` and body `tenant_id` in `bearer_jwt`; derive strictly from verified JWT + DB `tenant_memberships` | Cross-tenant header/body spoof tests return JWT tenant scope or `403`/`404` |
| JWT `alg=none` / key confusion / missing `iss`/`aud`/`exp` | Pinned single-family `algorithms`; mandatory `iss`, `aud`, `exp`, `nbf`, `tv`, `jti` | Tests rejecting `alg=none`, mismatched `iss`/`aud`, expired `exp`, wrong key (`401`) |
| Stale permission / disabled user after token issue | Authoritative PostgreSQL verification on sensitive routes; `<= 30s` max cache TTL on standard reads; instant Redis invalidation on write | Tests verifying disabled user, password reset, and role downgrade block admin mutations immediately (`0s`) and revoke refresh sessions |
| Concurrent multi-tab refresh race vs replay attack | `navigator.locks` + `BroadcastChannel` + `SELECT ... FOR UPDATE` + single-use `5s` rotated grace (`409`) + full `family_id` revocation on reuse | Pytest simulating concurrent rotated refresh (`409`, child survives) vs delayed/duplicate replay (`401`, entire `family_id` revoked) |
| Argon2id OOM / CPU DoS | Bounded `19 MiB` baseline (benchmarked before prod), `asyncio.Semaphore`, `128`-char cap, pre-hash rate limits | Pytest rejecting `> 128` char password fast (`422`), triggering `429` before hash, and verifying semaphore concurrency cap |
| Public reset token abuse before email setup | `/password/forgot` & `/reset` disabled (`501`) in V1; audited CLI reset only | Pytest verifying `/forgot` returns `501` while disabled and `icpe auth reset-password` audits + revokes refresh tokens |
| CSRF on `/auth/refresh` & `/auth/logout` | `SameSite=Lax` + `Origin`/`Referer` check + `X-CSRF-Token` | Pytest rejecting missing/mismatched `Origin` or `X-CSRF-Token` (`403`) |
| XSS token theft from storage | Refresh token in `HttpOnly` cookie only; access token in volatile JS memory | Vitest & Playwright E2E asserting `localStorage` & `sessionStorage` remain empty of tokens |
| RLS bypass or pooled connection bleed | `get_tenant_db` `set_config(..., true)` + `icpe_app_runtime` (`NOBYPASSRLS`) + `FOR ALL` RLS | Integration test against actual `icpe_app_runtime` role testing CRUD isolation and pool reuse |

---

## 15. Future Migration Path to External IdP (Without Application Redesign)

ICPE decouples **authentication (`TokenVerifier` protocol)** from **authorization (`TenantContext` + `tenant_memberships` + RLS)**:
- V1 implements `InternalJwtVerifier` using `users` (`password_hash`).
- Future SSO/OIDC (e.g., corporate IdP) adds `OidcJwksVerifier` and maps `(provider, external_subject)` via `external_identities -> users.id`.
- Domain routers, `get_tenant_db`, PostgreSQL RLS (`app.current_tenant_id`), RBAC dependencies, and frontend domain hooks remain completely unchanged.

---

## 16. Implementation Backlog & Decisions Requiring Product Owner Approval

### 16.1 Implementation Roadmap (Blocked Until PR #4 & Open Decisions Approved)

| Task ID | Deliverable | Suggested Owner | Dependencies | Acceptance Criteria & Verification |
| --- | --- | --- | --- | --- |
| `AUTH-01` | Add auth models (`users`, `tenant_memberships`, `refresh_tokens`, `password_reset_tokens`, `auth_security_events`, `external_identities`) + Alembic migration `0004` (`FOR ALL` RLS + DB role separation grants/revokes) | Backend / DB Lead | PO open decisions | Migration `upgrade -> downgrade -> upgrade` passes; `icpe_app_runtime`, `icpe_auth_lookup`, and `icpe_mcp_readonly` privilege tests pass |
| `AUTH-02` | Implement `Argon2id` + `asyncio.Semaphore` + rate limits, `/api/v1/auth/{login,refresh,logout,logout-all,me,switch-tenant,password/change}` + concurrent race (`409`) vs family reuse revocation, feature-flagged `/forgot`/`reset` (`501` in V1) | Backend Security Lead | `AUTH-01` | Unit/API tests pass for rotation, `5s` concurrency `409`, family replay revocation, `Origin`/`X-CSRF-Token`, rate limits, and Argon2id concurrency cap |
| `AUTH-03` | Harden `get_tenant_context` (`iss`, `aud`, `exp`, `nbf`, `tv`, `kid`, pinned `alg`, authoritative membership lookup, Redis fallback-to-DB) + `icpe_jwt_*` fail-closed settings | Backend Security Lead | `AUTH-01` | Pytest covers invalid claims, `alg=none`, header spoof rejection, `token_version` invalidation, and Redis-down DB fallback |
| `AUTH-04` | Enforce `require_roles(...)` RBAC dependencies across all `/api/v1/*` routes + `/api/v1/tenants/members` management APIs | Backend Lead | `AUTH-03`, **PO RBAC sign-off** | Exhaustive parameterized RBAC test matrix across `owner`/`admin`/`editor`/`viewer` passes |
| `AUTH-05` | Replace `get_db` with `get_tenant_db` (`set_config('app.current_tenant_id', ..., true)`) vs `get_auth_db` (`icpe_auth_lookup`) + fix `app.tenant_id` in `production-readiness-checklist.md` | Backend / DevOps Lead | `AUTH-01`, `AUTH-03` | Full FastAPI integration tests run under non-owner `icpe_app_runtime` verifying CRUD RLS and zero pool bleed |
| `AUTH-06` | Implement `icpe auth bootstrap-admin` and `icpe auth reset-password` CLIs with masked input and `auth_security_events` audit logs | Backend / DevOps Lead | `AUTH-01`, `AUTH-02` | CLI tests confirm atomic owner creation, password validation, refresh revocation, and zero secret output |
| `AUTH-07` | Implement TanStack Start `AuthProvider`, `/login` UI, `navigator.locks` + `BroadcastChannel` refresh coordination, Bearer header + CSRF attachment in `icpeClient.ts`, explicit `401` sign-in gating in `SiteContext.tsx` | Frontend Lead | `AUTH-02`, `AUTH-04` | Vitest + Playwright E2E confirm login, multi-tab reload refresh, `401` gate, zero `localStorage` tokens, and RTL layout |
| `AUTH-08` | Argon2id container hardware benchmark, proxy header validation test (`forwarded-allow-ips`), security regression suite, and CI gates | QA / Security Reviewer | `AUTH-01`..`AUTH-07` | Documented Argon2id benchmark on target container + full CI green |

### 16.2 Decisions Still Requiring Product Owner Approval

1. **RBAC Permission Matrix (Section 9):** Approve or adjust the proposed 4-role hierarchy (`owner`, `admin`, `editor`, `viewer`), specifically whether `editor` may trigger external sync/AI analysis jobs and whether `viewer` may list configured AI models.
2. **JWT Signing Algorithm (`EdDSA` vs `HS256`):** Approve `EdDSA` (`Ed25519` asymmetric keys + `kid`, recommended for worker/JWKS readiness) or `HS256` symmetric secret for V1.
3. **Token & Session Lifetimes:** Approve `15 minutes` access JWT, `7 days` sliding refresh TTL, `30 days` absolute session ceiling, and `0s` vs `<= 30s` standard-read auth cache staleness budget.
4. **V1 Password Recovery Scope:** Confirm keeping `/api/v1/auth/password/forgot` and `/reset` disabled (`501`) with operator CLI reset only for V1, OR prioritize adding an SMTP/email integration in `AUTH-02`.
5. **User Onboarding Policy & Production Proxy Topology:** Confirm invite-only onboarding (no public signup in V1) and single HTTPS origin (`/api/*` proxied to FastAPI behind trusted proxy IPs).

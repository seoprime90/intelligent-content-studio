# ADR-005: Internal Authentication & Authorization Architecture

- **Status:** Proposed (Architecture Approved in Principle; Open Implementation Decisions Listed in Section 16)
- **Date:** 2026-12-01
- **Deciders:** Product Owner, Engineering Manager / Chief Architect
- **Scope:** V1 Internal Authentication (`AuthN`), Role-Based Access Control (`AuthZ`), Session Management, Tenant Context & PostgreSQL RLS Wiring
- **Related Records:** Extends [`ADR-002`](ADR-002-backend-multitenancy.md); preserves [`ADR-001`](ADR-001-frontend-stack.md) (TanStack Start frontend), [`ADR-003`](ADR-003-rankmath-metadata.md), and [`ADR-004`](ADR-004-multi-provider-ai-architecture.md)

---

## 1. Context & Approved Product Decision

The Intelligent Content Studio (ICPE) repository currently enforces basic tenant scoping only through an early token/header dependency ([`backend/src/icpe/security/auth.py`](../../backend/src/icpe/security/auth.py)) and lacks users, tenant memberships, login/refresh/logout endpoints, password hashing, RBAC enforcement, frontend authentication state, and transaction-level PostgreSQL Row-Level Security (`app.current_tenant_id`) session wiring.

The Product Owner has approved the following V1 architectural constraint:

> **V1 Authentication Decision:** ICPE V1 will use an **internally managed authentication and authorization system implemented inside the FastAPI Modular Monolith**, backed by PostgreSQL (and Redis where beneficial). An external Identity Provider (such as Keycloak, Auth0, or external OIDC server) will **not** be introduced in V1, and the frontend remains **TanStack Start + React + TypeScript** (`ADR-001`, no Next.js migration).

---

## 2. Current Implementation vs. Proposed Design

To prevent mistaking future design for existing controls, the table below separates what exists in the repository at `6d9c86d` (`origin/main`) from what ADR-005 proposes to build:

| Area | Current Implementation (`origin/main`) | Limitation / Why Current State Is Not Production-Ready | Proposed ADR-005 Architecture |
| --- | --- | --- | --- |
| **User & Membership Data** | Only `tenants` table exists ([`models.py`](../../backend/src/icpe/db/models.py#L32-L40)); no `users`, `tenant_memberships`, or token tables exist. | No user identity persistence, password storage, or membership validation. | Dedicated `users`, `tenant_memberships`, `refresh_tokens`, `password_reset_tokens`, and optional `external_identities` bridge table. |
| **Auth Dependency** | [`get_tenant_context`](../../backend/src/icpe/security/auth.py#L23-L82) decodes HS256 JWT in `bearer_jwt` mode or trusts `X-Tenant-Id` in `dev_header` mode. | Does **not** validate `iss`, `aud`, `exp` requirement, `token_version`, active user status, or active `tenant_memberships` in DB. | Strict JWT verification (`iss`, `aud`, `exp`, `iat`, `nbf`, `sub`, `tenant_id`, `tv`, `jti`, pinned `alg` allowlist) + authoritative membership/status lookup. |
| **Password Security** | Not implemented (no Argon2/bcrypt dependency in [`pyproject.toml`](../../backend/pyproject.toml)). | Cannot authenticate human operators natively. | `Argon2id` password hashing (`pwdlib[argon2]` / `argon2-cffi`), account lockout backoff, and time-limited SHA-256 hashed reset tokens. |
| **Token Lifecycle** | No login, refresh, logout, or token revocation endpoints exist. | Long-lived static JWTs cannot be revoked upon logout, role change, or compromise. | Short-lived access JWTs (`15m`) + opaque single-use rotating refresh tokens stored hashed in PostgreSQL with family reuse detection. |
| **RBAC Enforcement** | `TenantContext.role` exists ([`auth.py`](../../backend/src/icpe/security/auth.py#L20)), defaulting to `"editor"` (JWT) or `"admin"` (`dev_header`); **zero endpoints inspect `ctx.role`**. | Any authenticated token within a tenant has implicit administrative power over credentials and AI config. | Declarative FastAPI dependency `require_role(...)` enforced across every domain router per RBAC matrix (Section 9). |
| **Frontend Session** | [`icpeClient.ts`](../../src/lib/api/icpeClient.ts#L44-L63) sends no `Authorization` header; [`SiteContext.tsx`](../../src/features/keywords/SiteContext.tsx#L53) only checks `/api/v1/health`. | Unauthenticated against `ICPE_AUTH_MODE=bearer_jwt`; HTTP `401` on domain calls leaves UI in live mode with empty lists. | In-memory short-lived access token + `HttpOnly; Secure; SameSite=Lax` refresh cookie (`Path=/api/v1/auth`) + CSRF defense + explicit `401` login gate. |
| **PostgreSQL RLS** | [`0003_rls_and_mcp_hardening.py`](../../backend/alembic/versions/0003_rls_and_mcp_hardening.py) enables `FOR SELECT` RLS on `app.current_tenant_id`; [`session.py`](../../backend/src/icpe/db/session.py#L51-L54) never sets `SET LOCAL`. | Table-owner connections bypass RLS; non-owner runtime roles return `0` rows; writes lack `WITH CHECK` policies. | `get_tenant_db` sets `set_config('app.current_tenant_id', :tid, true)` transaction-locally; migration `0004` adds `FOR ALL` RLS + non-owner runtime role. |

---

## 3. Authentication Architecture Overview

### 3.1 Security Boundaries & Request Flow

1. **Client Tier (Browser — TanStack Start React SPA):** Holds **only** the short-lived JWT access token in volatile JavaScript memory (`AuthProvider`). Refresh tokens are **never** stored in `localStorage`, `sessionStorage`, or readable JS variables.
2. **Same-Origin Reverse Proxy / BFF Edge:** Serves the TanStack Start SSR/Nitro app (`/`), static assets, and proxies `/api/*` to FastAPI under the **same origin** (e.g., `https://app.example.com/api/v1/...`), enabling `HttpOnly`, `Secure`, `SameSite=Lax` cookies without third-party cookie exemptions. (`VITE_ICPE_API_URL` may point to `/api/v1`.)
3. **API & Auth Tier (FastAPI Modular Monolith):** Owns `/api/v1/auth/*` (login, refresh, logout, password recovery, tenant switching), validates Bearer JWTs on all `/api/v1/*` domain calls, ignores client-supplied `X-Tenant-Id` in `bearer_jwt` mode, enforces RBAC, and binds each DB transaction to `app.current_tenant_id`.
4. **Persistence & State Tier (PostgreSQL 17 + Redis 7):** PostgreSQL is the system of record for `users`, `tenant_memberships`, `refresh_tokens`, `password_reset_tokens`, and `domain_events`. Redis acts strictly as an optional acceleration layer for login rate-limiting and short-TTL (`<= 60s`) revocation/version caching (degrading safely to PostgreSQL checks when configured or failing closed for rate limits as defined).

```mermaid
flowchart TD
    Browser["Browser SPA (TanStack Start + React)"]
    Mem["In-Memory Access JWT (No localStorage)"]
    CookieJar["HttpOnly Secure Cookie (icpe_refresh, Path=/api/v1/auth)"]
    Edge["Same-Origin Reverse Proxy / Nitro Server"]
    AuthAPI["FastAPI Auth Router (/api/v1/auth/*)"]
    DomainAPI["FastAPI Domain Routers (/api/v1/sites, /keywords, /ai)"]
    AuthDep["AuthN + Membership + RBAC Dependencies"]
    PG["PostgreSQL 17 (users, tenant_memberships, refresh_tokens, RLS)"]
    Redis["Redis 7 (Rate Limits & Short-TTL Revocation Cache)"]

    Browser --> Mem
    Browser --> CookieJar
    Browser -->|"Authorization: Bearer + JSON"| Edge
    CookieJar -->|"POST /api/v1/auth/refresh + X-CSRF-Token"| Edge
    Edge --> AuthAPI
    Edge --> DomainAPI
    AuthAPI --> PG
    AuthAPI --> Redis
    DomainAPI --> AuthDep
    AuthDep -->|"Verify JWT + Active Membership + Role"| Redis
    AuthDep -->|"Fallback / Authoritative Read + SET LOCAL app.current_tenant_id"| PG
```

### 3.2 Login, API Access, and Refresh Rotation Sequence

```mermaid
sequenceDiagram
    participant U as Browser (TanStack Start)
    participant A as FastAPI /api/v1/auth
    participant D as FastAPI Domain API
    participant P as PostgreSQL (RLS)

    U->>A: POST /api/v1/auth/login (email, password)
    A->>P: Lookup user (Argon2id verify) + active tenant_membership
    P-->>A: user + membership + role
    A->>P: INSERT refresh_tokens (SHA-256 hash, family_id)
    A-->>U: 200 OK {access_token, csrf_token, user, active_tenant} + Set-Cookie: icpe_refresh (HttpOnly, SameSite=Lax, Path=/api/v1/auth)

    Note over U: Stores access_token in JS memory only; refreshes before expiry or on reload.

    U->>D: GET /api/v1/sites (Authorization: Bearer access_token)
    D->>D: Validate JWT sig, iss, aud, exp, nbf, tv, membership, role
    D->>P: BEGIN + SELECT set_config('app.current_tenant_id', tenant_id, true)
    D->>P: SELECT sites WHERE tenant_id = ... (RLS enforced)
    P-->>D: Tenant-scoped rows
    D-->>U: 200 OK

    U->>A: POST /api/v1/auth/refresh (Cookie: icpe_refresh + X-CSRF-Token + Origin)
    A->>P: SELECT ... FOR UPDATE refresh_tokens WHERE token_hash = sha256(cookie)
    alt Token valid & unrevoked
        A->>P: Mark old token revoked_at=now(), insert child token in same family_id
        A-->>U: 200 OK {access_token, csrf_token} + Set-Cookie: new icpe_refresh
    else Token already revoked (Reuse / Theft Detected)
        A->>P: Revoke ALL tokens in family_id + audit auth.refresh_reuse_detected
        A-->>U: 401 Unauthorized + Clear icpe_refresh cookie
    end
```

---

## 4. Proposed Database Schema & Relationships

New authentication tables follow the existing ID conventions (`new_id("<prefix>")`, `String(64)` PKs, `TimestampMixin`, UTC timezone-aware `DateTime`) in [`backend/src/icpe/db/models.py`](../../backend/src/icpe/db/models.py).

```mermaid
erDiagram
    tenants ||--o{ tenant_memberships : "has members"
    users ||--o{ tenant_memberships : "belongs to"
    users ||--o{ refresh_tokens : "holds sessions"
    tenants ||--o{ refresh_tokens : "scopes session"
    users ||--o{ password_reset_tokens : "requests reset"
    users ||--o{ external_identities : "future OIDC link"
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
        datetime expires_at
        datetime revoked_at
        string revoke_reason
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
    external_identities {
        string id PK
        string user_id FK
        string provider
        string external_subject
    }
```

### Schema Design Details

1. **`users`**:
   - `email`: Stored trimmed and lowercased with case-insensitive unique index (`CREATE UNIQUE INDEX uq_users_email_lower ON users (lower(email))`).
   - `password_hash`: Nullable `Text` (always populated for internal password users; nullable only to preserve clean future migration to external IdP-only accounts via `external_identities`). **Excluded from all read DTOs, logs, and MCP `icpe_mcp_readonly` grants.**
   - `status`: `active | disabled | locked`.
   - `token_version`: Monotonic `Integer` (`default=1`); incremented on password reset/change, explicit `logout-all`, or account suspension to invalidate active access JWTs immediately upon verification.
   - `is_platform_admin`: `Boolean` (`default=False`), reserved strictly for explicitly audited cross-tenant platform maintenance CLI/ops tasks — never bypasses `tenant_memberships` implicitly on normal domain routes.
2. **`tenant_memberships`**:
   - `UniqueConstraint("user_id", "tenant_id", name="uq_tenant_memberships_user_tenant")`.
   - `role`: `owner | admin | editor | viewer`.
   - `status`: `active | invited | suspended`. Only `active` memberships can resolve `TenantContext` or issue tokens.
   - `is_default`: `Boolean` identifying the default tenant selected at login when no explicit login tenant choice is supported or requested.
3. **`refresh_tokens`**:
   - `id` (`rt_<hex>`), `family_id` (`fam_<hex>`), `token_hash` (`String(64)` unique SHA-256 hex digest of the raw secret — raw token is **never** stored).
   - `parent_token_id`: Self-referential FK (`ON DELETE SET NULL`) preserving full rotation lineage for forensic audit.
   - Indexed on `(user_id, revoked_at)` and `(family_id, revoked_at)` for fast family revocation and session cleanup.
4. **`password_reset_tokens`**:
   - `token_hash` (`String(64)` unique SHA-256 hex digest), `expires_at` (`now + 15 minutes`), `used_at` (single-use atomic `UPDATE ... WHERE used_at IS NULL AND expires_at > now()`).
5. **Security Audit Logging (`domain_events` + `auth_security_events`)**:
   - Tenant-scoped auth actions (`auth.login.succeeded`, `auth.tenant.switched`, `auth.member.role_updated`, `auth.refresh_reuse_detected`) write to [`domain_events`](../../backend/src/icpe/db/models.py) with redacted metadata (never passwords, JWTs, or reset tokens).
   - Pre-tenant / failed-login security events (unknown email, bad password, lockout triggered) write to a dedicated `auth_security_events` table (with masked email hash + IP prefix) so failed logins never fabricate a fake `tenant_id`.

---

## 5. Password Hashing & Password Recovery

### 5.1 Password Policy & Hashing
- **Algorithm:** `Argon2id` via `pwdlib[argon2]` (backed by `argon2-cffi`), configured to meet OWASP minimum recommendations (`time_cost=3`, `memory_cost=65536` [64 MiB], `parallelism=1`, `hash_len=32`, `salt_len=16`), benchmarked on target worker CPU to stay cleanly under `~150ms`.
- **Rehashing:** On successful login, if stored hash parameters are older than active configuration (`hasher.verify_and_update`), transparently re-hash and persist the upgraded hash.
- **Validation Rules:** Minimum length **12** characters, maximum **128** characters (prevents Argon2id CPU/memory DoS on multi-kilobyte passwords), reject leading/trailing control characters, and verify against normalized email/display name substrings.
- **Brute-Force Defense:** Per-account + per-IP sliding-window rate limits (Redis with safe DB counter fallback `failed_login_attempts` / `locked_until`): e.g., temporary progressive lockout (`5` consecutive failures -> `5 minutes`, `10` -> `30 minutes`, always audited) plus constant-time dummy Argon2id verification when email does not exist to eliminate timing user enumeration.

### 5.2 Password Recovery & Change Flow
- **`POST /api/v1/auth/password/forgot`:** Accepts `{ "email": "..." }`. Always returns HTTP `202 Accepted` with identical generic message regardless of whether the account exists or is active (prevents account enumeration). Rate-limited by IP and normalized email.
- **Reset Token Issuance:** Generates `secrets.token_urlsafe(32)`, stores only `sha256(token)` with `15 minute` expiry in `password_reset_tokens`, and invalidates prior unused reset tokens for that `user_id`.
- **Delivery Boundary (V1):** Because ICPE V1 has no outbound SMTP/transactional email adapter configured yet, ADR-005 isolates token delivery behind a `PasswordResetNotifier` protocol:
  - Production email transport (`SMTP` / transactional API) must be wired via `PasswordResetNotifier` before self-service reset is enabled in UI.
  - Until email transport is configured, `/auth/password/forgot` returns `202` without issuing externally exposed links in HTTP responses or plaintext logs, and administrators reset passwords out-of-band using an audited admin CLI command (`icpe auth reset-password --email ...`) requiring DB/ops access.
- **`POST /api/v1/auth/password/reset` & `POST /api/v1/auth/password/change`:** Validates token/current password, updates `password_hash`, increments `users.token_version`, sets `password_changed_at = utcnow()`, and atomically revokes all active rows in `refresh_tokens` for that user.

---

## 6. JWT Access-Token Lifecycle & Validation

### 6.1 Required JWT Claims
```json
{
  "iss": "https://icpe.internal/auth",
  "aud": "icpe-api-v1",
  "sub": "usr_019abc...",
  "tenant_id": "tenant-demo-001",
  "role": "admin",
  "tv": 1,
  "jti": "9c2e8f10-4b2a-4c32-a910-123456789abc",
  "iat": 1764576000,
  "nbf": 1764576000,
  "exp": 1764576900,
  "idp": "internal"
}
```

### 6.2 Verification Rules (`get_tenant_context` Hardening)
Every authenticated request in `ICPE_AUTH_MODE=bearer_jwt` MUST pass all checks in order:
1. **Header Extraction:** Require `Authorization: Bearer <jwt>` (401 with `WWW-Authenticate: Bearer` otherwise). Never fall back to `X-Tenant-Id`, `X-Dev-User`, or request-body `tenant_id`.
2. **Cryptographic & Header Validation:**
   - Reject missing/unsupported `alg` or `alg == "none"`. Only accept explicitly configured algorithm allowlist (`["EdDSA"]` or `["RS256"]` or `["HS256"]`; **never** mix symmetric and asymmetric algorithms in one verifier).
   - Resolve verification key by `kid` header when multi-key rotation is active.
   - Enforce `verify_signature=True`, `require=["exp", "iat", "iss", "aud", "sub", "tenant_id", "tv", "jti"]`, strict `issuer=settings.icpe_jwt_issuer`, `audience=settings.icpe_jwt_audience`, and small clock-skew leeway (`<= 15s`).
   - Enforce maximum access-token TTL policy (`<= 15 minutes` default, configurable up to `30 minutes` max).
3. **Authoritative Server-Side Membership & Status Check:**
   - Look up `(user_id=sub, tenant_id=tenant_id)` (cached briefly in Redis `< 30s` by `(user_id, tenant_id, tv)` and explicitly invalidated on password reset, logout-all, suspension, or role update; authoritative fallback to PostgreSQL).
   - Verify `user.status == "active"`, `user.token_version == claims["tv"]`, `tenant.status == "active"`, and `membership.status == "active"`.
   - Use **DB `membership.role`** (or reject if token `role` mismatches `membership.role` after role downgrade) to construct `TenantContext(tenant_id=..., user_id=sub, actor=user.email, role=membership.role)`.
4. **Local Development Boundary:** `ICPE_AUTH_MODE=dev_header` remains strictly restricted to `ICPE_ENV in ("development", "test")` (enforced by existing fail-closed `Settings.validate_production_security` validator in [`config.py`](../../backend/src/icpe/config.py#L107-L148)).

---

## 7. Refresh-Token Rotation, Revocation & Reuse Detection

- **Lifetime:** Sliding/bounded refresh TTL of **`7 days`** (hard absolute max session ceiling `30 days` or bounded by `family_created_at`, subject to PO sign-off).
- **Format:** `<token_id>.<random_url_safe_32bytes>` so FastAPI can look up by indexed `id` or `sha256(secret)` in constant time (`hmac.compare_digest` verification).
- **Rotation Mechanics:**
  - `POST /api/v1/auth/refresh` starts a database transaction and locks the matching `refresh_tokens` row with `SELECT ... FOR UPDATE`.
  - Checks `expires_at > utcnow()`, user `status == "active"`, and membership `status == "active"`.
  - If `revoked_at IS NOT NULL`: **Refresh Token Reuse Detected**. Immediately sets `revoked_at = utcnow(), revoke_reason = 'reuse_detected'` for **all** active tokens sharing `family_id`, increments `users.token_version`, logs `auth.refresh_reuse_detected`, clears the cookie, and returns `401 Unauthorized`.
  - If valid: marks the presented row `revoked_at = utcnow(), revoke_reason = 'rotated'`, inserts a new child row (`parent_token_id`, `replaced_by_token_id`, same `family_id`), issues a new short-lived access JWT + rotated `icpe_refresh` cookie + fresh CSRF token.
- **Explicit Revocation:**
  - `POST /api/v1/auth/logout`: Revokes the active refresh token (and clears cookies).
  - `POST /api/v1/auth/logout-all`: Revokes all `refresh_tokens` for `user_id`, bumps `users.token_version`, clears cookie.

---

## 8. Secure Frontend Session Management (TanStack Start) & CSRF Protection

1. **Refresh Token Isolation:** Delivered exclusively via `Set-Cookie: icpe_refresh=...; HttpOnly; Secure; SameSite=Lax; Path=/api/v1/auth; Max-Age=604800` (`Secure` omitted only on explicit local HTTP `development` loopback). **Never stored in `localStorage` or `sessionStorage`.**
2. **Access Token Isolation:** Stored in React memory inside `AuthProvider` (cleared automatically on tab close/reload). On page load or initial `401`, `icpeClient.ts` performs a single-flight deduplicated `POST /api/v1/auth/refresh` request (`credentials: "include"`) to obtain a fresh access JWT transparently.
3. **CSRF Defense (Cookie-Bearing Auth Endpoints):**
   - Because `/api/v1/auth/refresh`, `/api/v1/auth/logout`, and `/api/v1/auth/logout-all` rely on the ambient `icpe_refresh` cookie, they MUST require **both**:
     1. **Origin / Referer Validation:** Reject requests whose `Origin` (or `Referer` origin when `Origin` is absent on same-origin requests) does not match `settings.cors_origins_list` / expected app origin.
     2. **Double-Submit Custom Header (`X-CSRF-Token`)**: On login/refresh, FastAPI sets a non-HttpOnly `icpe_csrf` cookie (or returns an HMAC-bound CSRF token tied to the refresh session id in JSON) and requires callers to echo it in `X-CSRF-Token`. Cross-origin forms and naive `<img>`/`<form>` CSRF attacks cannot read or attach custom headers.
   - Standard domain endpoints (`/api/v1/sites/*`, `/api/v1/ai/*`, etc.) accept **only** `Authorization: Bearer <access_token>` (not cookies), so browsers never auto-attach credentials on cross-site requests.
   - Existing `createCsrfMiddleware` in [`src/start.ts`](../../src/start.ts#L23-L35) remains intact protecting TanStack Start server functions.
4. **Live vs. Unauthenticated vs. Demo Mode Boundary ([`SiteContext.tsx`](../../src/features/keywords/SiteContext.tsx)):**
   - Currently `SiteContext.tsx` uses `/api/v1/health` (`200 OK`) to switch `mode = "live"`. Once authentication is active, `/api/v1/health` and `/api/v1/health/live` stay unauthenticated for load balancers, while `AuthProvider` gates protected app routes on authenticated state (`/login` redirect or explicit sign-in prompt when `401` is returned in `bearer_jwt` mode). Demo mode (`DemoBadge`) must **only** activate when backend health is unreachable or explicitly toggled in local dev/demo — never by swallowing a `401 Unauthorized` as empty site data.
5. **CORS Hardening:** In production, `Access-Control-Allow-Credentials: true` must pair strictly with explicit HTTPS origin allowlists in `ICPE_CORS_ORIGINS` (already enforced non-wildcard in `main.py` outside `dev`/`test`) and `allow_headers=["Authorization", "Content-Type", "X-CSRF-Token", "X-Request-Id"]` (replacing `"*"` in production).

---

## 9. Authentication API Contracts (`/api/v1/auth` & `/api/v1/tenants`)

All auth endpoints reside under `/api/v1/auth` and validate schemas strictly with Pydantic v2 (`extra="forbid"` on request DTOs, no secrets serialized on response DTOs).

| Method & Path | Auth Required | Request Payload | Response (`2xx`) & Cookie Behavior | Error Codes |
| --- | --- | --- | --- | --- |
| `POST /api/v1/auth/login` | Anonymous (Rate-limited) | `{ email, password, tenant_id?: str }` | `200 OK`: `{ access_token, token_type: "bearer", expires_in, csrf_token, user, active_tenant, memberships[] }` + `Set-Cookie: icpe_refresh` (`HttpOnly`) | `401` invalid credentials (generic), `403` disabled/locked/no active membership, `429` rate limit |
| `POST /api/v1/auth/refresh` | `icpe_refresh` Cookie + `X-CSRF-Token` + Origin | Empty body | `200 OK`: `{ access_token, token_type: "bearer", expires_in, csrf_token }` + rotated `icpe_refresh` cookie | `401` missing/expired/reused/revoked token, `403` CSRF/Origin mismatch |
| `POST /api/v1/auth/logout` | `icpe_refresh` Cookie + `X-CSRF-Token` + Origin | Empty body | `204 No Content` + clears `icpe_refresh` & `icpe_csrf` cookies | `403` CSRF/Origin mismatch |
| `POST /api/v1/auth/logout-all` | Bearer JWT (+ optional CSRF if cookie used) | Empty body | `204 No Content` (revokes all user refresh families & bumps `token_version`) | `401` |
| `GET /api/v1/auth/me` | Bearer JWT | — | `200 OK`: `{ user: {id, email, display_name, status}, active_tenant: {id, name, role}, memberships: [{tenant_id, tenant_name, role, is_default}] }` | `401` |
| `POST /api/v1/auth/switch-tenant` | Bearer JWT + `icpe_refresh` Cookie (optional/recommended) | `{ tenant_id }` | `200 OK`: New `{ access_token, active_tenant, csrf_token }` + rotated refresh token scoped to target `tenant_id` **after verifying active `tenant_memberships` row in DB** | `401`, `403` if user has no active membership in `tenant_id` |
| `POST /api/v1/auth/password/forgot` | Anonymous (Rate-limited) | `{ email }` | `202 Accepted`: `{ detail: "If an account exists, recovery instructions have been processed." }` | `422`, `429` |
| `POST /api/v1/auth/password/reset` | Anonymous (Rate-limited) | `{ token, new_password }` | `204 No Content` (revokes all sessions) | `400`/`422` invalid/expired token or weak password |
| `POST /api/v1/auth/password/change` | Bearer JWT | `{ current_password, new_password }` | `204 No Content` (revokes all refresh sessions & bumps `token_version`) | `401`, `422` |
| `GET/POST/PATCH/DELETE /api/v1/tenants/members` | Bearer JWT (`owner` / `admin`) | Invite/create user membership, update `role`, revoke access | `200` / `201` / `204` scoped strictly to `ctx.tenant_id` | `401`, `403`, `409` (cannot demote/remove last active `owner`) |

---

## 10. Authorization & Server-Side RBAC Permission Matrix

### 10.1 Role Definitions
- **`owner`**: Full tenant governance, member & role assignment (including promoting/demoting `admin`), credentials/integrations, AI budget & routing control, destructive tenant configuration. Every active tenant must retain at least one active `owner`.
- **`admin`**: Manages site integrations, credentials, AI providers/models/routing profiles, sync jobs, SEO approvals, and non-owner members (`editor`/`viewer`). Cannot delete tenant or modify `owner` roles.
- **`editor`**: Executes daily SEO Intelligence operations: triggers sync/analyze jobs, curates keywords, edits/approves mappings, overrides search intent, creates/edits/splits/merges/undoes topic clusters, approves/rejects recommendations. Cannot view/modify integration credentials or AI billing/provider config.
- **`viewer`**: Read-only operator across dashboards, inventory, keywords, intents, clusters, intelligence reports, and sync history. Cannot mutate data, trigger costly sync/AI jobs, or view credential metadata/audit configs.

### 10.2 FastAPI Enforcement Mechanism
Routers replace raw `Depends(get_tenant_context)` with explicit authorization dependencies:
- `ReadOnlyContext = Annotated[TenantContext, Depends(require_roles("owner", "admin", "editor", "viewer"))]`
- `EditorContext = Annotated[TenantContext, Depends(require_roles("owner", "admin", "editor"))]`
- `AdminContext = Annotated[TenantContext, Depends(require_roles("owner", "admin"))]`
- `OwnerContext = Annotated[TenantContext, Depends(require_roles("owner"))]`

### 10.3 Endpoint Permission Matrix

| Resource / Action Group | Existing Routes | `owner` | `admin` | `editor` | `viewer` | Anonymous |
| --- | --- | --- | --- | --- | --- | --- |
| Liveness & Readiness Probes | `GET /api/v1/health`, `/health/live`, `/health/ready` | Allow | Allow | Allow | Allow | Allow |
| Auth Session & Self Profile | `/api/v1/auth/me`, `/logout-all`, `/switch-tenant`, `/password/change` | Allow | Allow | Allow | Allow | Deny (`401`) |
| Auth Login / Refresh / Forgot / Reset | `/api/v1/auth/login`, `/refresh`, `/logout`, `/password/forgot`, `/reset` | — | — | — | — | Allow *(rate-limited / CSRF)* |
| Tenant Memberships (manage `owner` role) | `/api/v1/tenants/members/*` | Allow | Deny (`403`) | Deny (`403`) | Deny (`403`) | Deny (`401`) |
| Tenant Memberships (`editor`/`viewer`) | `GET/POST/PATCH/DELETE /api/v1/tenants/members` | Allow | Allow | Deny (`403`) | Deny (`403`) | Deny (`401`) |
| Sites Read | `GET /api/v1/sites`, `/sites/{id}` | Allow | Allow | Allow | Allow | Deny (`401`) |
| Sites Create / Update & Integrations | `POST/PATCH /sites*`, `PUT /sites/{id}/integrations/{wordpress\|rankmath\|gsc}` | Allow | Allow | Deny (`403`) | Deny (`403`) | Deny (`401`) |
| Sync Trigger & History | `POST /sites/{id}/sync` (mutating) vs `GET /sync/history` (read) | Allow | Allow | `POST`: Allow / `GET`: Allow | `POST`: Deny (`403`) / `GET`: Allow | Deny (`401`) |
| Inventory, Keywords, Mappings, Intent, Clusters, Intelligence (Read) | `GET /sites/{id}/{inventory\|keywords\|mappings\|intent\|clusters\|intelligence}/*` | Allow | Allow | Allow | Allow | Deny (`401`) |
| Keywords, Mappings, Intent, Clusters, Intelligence (Mutate / Analyze / Approve) | `POST/PATCH` on `/keywords`, `/mappings`, `/intent`, `/clusters`, `/intelligence` | Allow | Allow | Allow | Deny (`403`) | Deny (`401`) |
| AI Capabilities Catalog | `GET /api/v1/ai/capabilities` | Allow | Allow | Allow | Allow | Require Auth (`401`) *(harden from anonymous)* |
| AI Providers, Models, Task Profiles & Rules (Mutate / Test) | `POST/PATCH /api/v1/ai/{providers\|models\|task-profiles}*` | Allow | Allow | Deny (`403`) | Deny (`403`) | Deny (`401`) |
| AI Usage, Logs, Audit Logs, Evaluations (Read) | `GET /api/v1/ai/{providers\|models\|task-profiles\|usage\|logs\|audit-logs\|evaluations}` | Allow | Allow | Read-only subset (`models`, `evaluations`) or `403` for `audit-logs`/`providers` | Deny (`403`) for `logs`/`audit-logs`/`providers` | Deny (`401`) |
| AI Evaluations Create | `POST /api/v1/ai/evaluations` | Allow | Allow | Allow | Deny (`403`) | Deny (`401`) |

---

## 11. Initial Administrator Provisioning

1. **No Hardcoded Default Admin Credentials:** Database migrations (`alembic upgrade head`) and `dev` seed helpers must **never** insert a fixed admin password or hardcoded secret into PostgreSQL.
2. **Idempotent Operator CLI Bootstrap (`uv run python -m icpe.cli bootstrap-admin`):**
   - Reads `ICPE_BOOTSTRAP_ADMIN_EMAIL`, password from an interactive masked `getpass` prompt or `ICPE_BOOTSTRAP_ADMIN_PASSWORD_FILE` / stdin (never CLI flags, avoiding `ps` exposure, and never logged).
   - Validates password strength (`>= 12` chars) and creates the initial `Tenant` (e.g. `tenant-primary` or specified `--tenant-id`/`--tenant-name`), `User`, and `TenantMembership(role="owner", status="active", is_default=True)` inside one atomic transaction.
   - Fails safely if an active `owner` already exists unless `--ensure` is passed without resetting an existing user's password silently.
3. **Optional Container First-Boot Bootstrap (Controlled):** In automated container deploys where CLI access is restricted, an explicit `bootstrap` entrypoint runs once at deploy time reading `ICPE_BOOTSTRAP_ADMIN_EMAIL` + `ICPE_BOOTSTRAP_ADMIN_PASSWORD` only if `SELECT count(*) FROM users` is `0`, then clears/does not persist the password env var in DB beyond Argon2id hash.

---

## 12. Tenant Isolation & PostgreSQL RLS Integration

### 12.1 Closing the Existing RLS Session Gap
Inspecting [`0003_rls_and_mcp_hardening.py`](../../backend/alembic/versions/0003_rls_and_mcp_hardening.py) and [`backend/src/icpe/db/session.py`](../../backend/src/icpe/db/session.py) revealed that PostgreSQL RLS currently covers `FOR SELECT` only on `app.current_tenant_id`, and FastAPI never sets `app.current_tenant_id` on pooled DB sessions. ADR-005 closes this gap end-to-end:

1. **Transaction-Scoped Session Context (`get_tenant_db`):**
   - Authentication (`get_tenant_context`) runs **first** using an auth-lookup session (with a dedicated restricted `auth_lookup` role or `tenants`/`users`/`tenant_memberships` read scope) to resolve authoritative `tenant_id`, `user_id`, and `role`.
   - Domain handlers obtain `db` via `get_tenant_db(ctx, base_db)` which begins/ensures a transaction and executes:
     ```sql
     SELECT set_config('app.current_tenant_id', :tenant_id, true);
     ```
     Because the third parameter (`is_local`) is `true`, PostgreSQL automatically resets `app.current_tenant_id` at `COMMIT`/`ROLLBACK`, eliminating **connection-pool cross-tenant bleed** across asyncpg pooled connections!
2. **Alembic Migration `0004` RLS Completeness:**
   - Upgrade every tenant table policy from `FOR SELECT` to **`FOR ALL`** with explicit `USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''))` and **`WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''))`** so cross-tenant `INSERT`, `UPDATE`, and `DELETE` are blocked by PostgreSQL itself, not just ORM filters.
   - Enable `FOR ALL` RLS on `refresh_tokens` (`tenant_id`) and `tenant_memberships` (`tenant_id`, plus scoped lookup policy during login/me/switch-tenant via `app.current_user_id` or `auth_service` role).
3. **Dedicated Non-Owner Runtime Role (`icpe_app_runtime`):**
   - Migrations execute as schema owner (`icpe_migrator`).
   - Production FastAPI `DATABASE_URL` connects as `icpe_app_runtime` (`NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS`) with DML (`SELECT, INSERT, UPDATE, DELETE`) only, so PostgreSQL actually enforces RLS policies (never bypassed by table ownership).
   - Update [`production-readiness-checklist.md`](../../docs/operations/production-readiness-checklist.md) references from `app.tenant_id` to `app.current_tenant_id` during implementation.
   - Restrict `icpe_mcp_readonly` to revoke all access to `users`, `refresh_tokens`, and `password_reset_tokens` (as well as `encrypted_credentials`).

---

## 13. Credential & Signing-Key Management

- **Strict Secret Separation:**
  - `ICPE_CREDENTIAL_ENCRYPTION_KEY`: 32-byte URL-safe base64 Fernet key strictly for WordPress / GSC / AI provider secrets at rest (`CredentialVault`).
  - **JWT Signing Key(s):** Separate cryptographic secret/keypair from `ICPE_CREDENTIAL_ENCRYPTION_KEY` — **never derive one from the other in production**.
- **Algorithm & Key Rotation Readiness (`kid`):**
  - Support `EdDSA` (`Ed25519`, preferred asymmetric option so verification keys can be shared safely or mapped to future JWKS without exposing signing private keys) or `HS256` (`>= 32` random high-entropy bytes).
  - Configuration pattern:
    - `ICPE_JWT_ALGORITHM` (`HS256` or `EdDSA` / `RS256`)
    - `ICPE_JWT_ACTIVE_KID` (e.g., `k-2026-12`)
    - `ICPE_JWT_SIGNING_KEY` (active private/HMAC key, `repr=False`, `hide_input_in_errors=True`)
    - `ICPE_JWT_VERIFICATION_KEYS` (optional JSON/env keyset mapping previous `kid -> key` during rolling key rotation so existing `<15m` access tokens remain valid across rotation without downtime).
  - Fail closed at startup in `ICPE_ENV=production` if signing keys, `ICPE_JWT_ISSUER`, `ICPE_JWT_AUDIENCE`, or `ICPE_CREDENTIAL_ENCRYPTION_KEY` are missing, weak, or identical.
- **Zero Secret Leakage:** Never log `Authorization` headers, cookies, `password`, `password_hash`, `token`, `csrf_token`, `access_token`, or raw `refresh_token`. Apply log redaction filters and `Field(..., repr=False)` on all sensitive schema/settings models.

---

## 14. Security Threat Analysis & Test Requirements

| Threat | Vector / Failure Mode | Architectural Mitigation | Required Verification Test |
| --- | --- | --- | --- |
| **Client-Spoofed `tenant_id`** | Attacker sends `X-Tenant-Id: other-tenant` or `"tenant_id"` in JSON body | Ignore `X-Tenant-Id` and body `tenant_id` in `bearer_jwt` mode; resolve `tenant_id` solely from verified JWT + active DB `tenant_memberships` | Test cross-tenant header/body spoof returns `200` scoped to JWT tenant (or `403`/`404` on foreign resource ID) |
| **JWT Algorithm Confusion / Weak Verification** | `alg=none`, RS/HS public-key confusion, missing `iss`/`aud`/`exp` | Explicit single-family `algorithms=[settings.icpe_jwt_algorithm]`; require `exp, iat, nbf, iss, aud, sub, tenant_id, tv, jti` | Pytest rejecting `alg=none`, wrong `iss`, wrong `aud`, expired `exp`, missing `tv` (`401`) |
| **Stale Access Token After Revocation/Demotion** | User disabled, password reset, or role downgraded during 15m TTL | DB/cache lookup of `user.status`, `user.token_version`, `membership.status`, and `membership.role` on request | Test password reset / role downgrade / disable immediately rejects previously issued active JWT (`401` / `403`) |
| **Refresh Token Theft & Replay** | Intercepted `icpe_refresh` cookie replayed after rotation | Single-use `SELECT ... FOR UPDATE` rotation; reuse of revoked token revokes entire `family_id` & bumps `token_version` | Pytest proving replay of rotated refresh token returns `401` and revokes the legitimate child token in same family |
| **XSS Token Exfiltration** | Malicious script reads `localStorage` | Refresh token stored exclusively in `HttpOnly` cookie; access token stored only in volatile JS memory (`AuthProvider`) | Frontend unit/E2E check asserting `localStorage` & `sessionStorage` contain zero tokens after login/refresh |
| **CSRF on Cookie Auth Endpoints** | Evil site submits form/fetch to `/auth/refresh` or `/auth/logout` | `SameSite=Lax` + strict `Origin`/`Referer` check + required `X-CSRF-Token` header on cookie auth endpoints | Pytest verifying `/auth/refresh` & `/auth/logout` reject missing/bad `Origin` or `X-CSRF-Token` with `403` |
| **Brute Force / Credential Stuffing / Enumeration** | High-rate login guesses or email probing on `/login`, `/forgot` | Normalized email + IP rate limiting, account lockout backoff, constant-time dummy Argon2id verify, uniform `202` on `/forgot` | Pytest verifying lockout (`429`/`403`) after threshold and identical status/shape on `/forgot` for valid vs unknown emails |
| **Privilege Escalation (Horizontal/Vertical)** | `viewer` or `editor` hits `/ai/providers` or `/sites/*/integrations/*` | Server-side `require_roles(...)` dependency on every endpoint per RBAC matrix | Automated RBAC matrix test across `owner`, `admin`, `editor`, `viewer` for every route group (`403` verification) |
| **PostgreSQL RLS Bypass / Pool Bleed** | Table-owner connection bypasses RLS or pooled session retains old `tenant_id` | Non-owner `NOBYPASSRLS` runtime role + `set_config('app.current_tenant_id', ..., true)` (`is_local=true`) + `FOR ALL` policies | Integration test using non-owner DB role checking cross-tenant `SELECT`/`INSERT`/`UPDATE`/`DELETE` & sequential pool reuse |
| **Log / Traceback Credential Disclosure** | Secrets leaked in `ValidationError`, audit logs, or HTTP logs | `hide_input_in_errors=True`, `repr=False`, `SecretStr` / masked log filters, hash-only DB tokens | Tests asserting passwords, JWTs, reset tokens, and refresh tokens never appear in error strings, `domain_events`, or logs |

---

## 15. Future Migration Path to External IdP (Without Application Redesign)

ICPE avoids lock-in to internal passwords while staying Keycloak-free in V1 by isolating **who authenticated the user (`AuthN`)** from **what tenant & role they hold inside ICPE (`AuthZ`)**:

1. **Pluggable `TokenVerifier` Strategy:** Extract token validation behind an internal protocol (`TokenVerifier.verify(token) -> VerifiedClaims(provider, external_subject, email, issued_at, ...)`). V1 ships `InternalJwtVerifier`; a future OIDC release adds `OidcJwksVerifier` resolving keys from an IdP's `.well-known/openid-configuration` / `jwks_uri`.
2. **Identity Mapping Table (`external_identities`):** Maps `(provider, external_subject)` -> `users.id`. Existing `tenant_memberships`, `sites`, `domain_events`, and `ai_providers` remain keyed strictly by internal `users.id` and `tenants.id`.
3. **Frontend Abstraction (`AuthProvider`):** UI calls `authClient.login()` / `authClient.getSession()` / `authClient.logout()`. Moving to OIDC Authorization Code + PKCE later replaces only the `/login` form / `/auth/refresh` implementation inside FastAPI or BFF callbacks while leaving all TanStack Query hooks (`icpeClient.ts`) and domain views untouched.
4. **Domain Independence:** All domain routers, services, repositories, and PostgreSQL RLS policies depend **only** on `TenantContext` and `app.current_tenant_id`, requiring zero domain refactoring during future SSO/IdP adoption.

---

## 16. Implementation Roadmap & Open Decisions Requiring Product Owner Approval

### 16.1 Proposed Implementation Backlog

| Task ID | Scope Summary | Suggested Owner | Dependencies | Acceptance Criteria & Required Tests |
| --- | --- | --- | --- | --- |
| `AUTH-01` | Add `users`, `tenant_memberships`, `refresh_tokens`, `password_reset_tokens`, `auth_security_events`, `external_identities` models + Alembic migration `0004` (including `FOR ALL` RLS & `icpe_mcp_readonly` revokes) | Backend / DB Lead | PO approval on open decisions | `alembic upgrade -> downgrade -> upgrade` passes in CI; migration tests pass against non-owner `NOBYPASSRLS` role |
| `AUTH-02` | Implement `Argon2id` password hashing, `PasswordResetNotifier` boundary, and `/api/v1/auth/{login,refresh,logout,logout-all,me,switch-tenant,password/*}` | Backend Security Lead | `AUTH-01` | Unit + API tests cover Argon2id verify, rotation, family reuse revocation, CSRF/Origin `403`, lockout, uniform `/forgot` `202` |
| `AUTH-03` | Harden `get_tenant_context` (`iss`, `aud`, `exp`, `nbf`, `tv`, `alg` allowlist, active DB `TenantMembership`, reject client `tenant_id`) + `kid` signing-key config & rotation support | Backend Security Lead | `AUTH-01` | Tests verify `iss`/`aud`/`exp`/`alg=none` rejection, header-spoof failure, and immediate invalidation on `token_version` bump |
| `AUTH-04` | Enforce `require_roles(...)` RBAC matrix across all `/api/v1/*` domain routes + add `/api/v1/tenants/members` CRUD | Backend Lead | `AUTH-03` | Exhaustive parameterized RBAC test matrix across `owner`, `admin`, `editor`, `viewer` returns exact `200`/`403` responses |
| `AUTH-05` | Wire `get_tenant_db` (`SET LOCAL app.current_tenant_id`) + separate `icpe_app_runtime` non-owner DB role & update `production-readiness-checklist.md` | Backend / DevOps Lead | `AUTH-01`, `AUTH-03` | Integration tests confirm `SELECT`/`INSERT`/`UPDATE`/`DELETE` RLS isolation under non-owner role & zero asyncpg pool bleed |
| `AUTH-06` | Add `icpe bootstrap-admin` CLI command & documentation | Backend / DevOps Lead | `AUTH-01`, `AUTH-02` | CLI tests confirm idempotent owner creation, strong-password enforcement, and zero secret echo in stdout/logs |
| `AUTH-07` | Build TanStack Start `AuthProvider`, `/login` UI, member management view, single-flight silent refresh + CSRF handling in `icpeClient.ts`, and `401` gating in `SiteContext.tsx` | Frontend Lead | `AUTH-02`, `AUTH-04` | Vitest + Playwright E2E verify login, reload refresh via `HttpOnly` cookie, zero `localStorage` tokens, `401` handling, and RTL layout |
| `AUTH-08` | End-to-end security regression suite, Bandit/dependency audit CI check, and staging smoke validation | QA / Security Reviewer | `AUTH-01`..`AUTH-07` | Full CI (`ruff`, `mypy`, `pytest`, `eslint`, `tsc`, `vitest`, `vite build`) + security test suite green |

### 16.2 Open Decisions Requiring Product Owner Approval

Before starting `AUTH-01`..`AUTH-07`, the Product Owner must approve:

1. **JWT Signing Algorithm for V1 (`HS256` vs `EdDSA`):** Confirm whether V1 starts with `HS256` (single FastAPI monolith verifier, simplest env config) or `EdDSA` (`Ed25519` asymmetric keypair from day one to prepare for future independent worker/service JWT verification and JWKS). *(Recommended: `EdDSA` with `HS256` dev compatibility, or explicit `ICPE_JWT_PRIVATE_KEY`.)*
2. **Token Lifetimes & Idle Timeout:** Confirm defaults of **`15 minutes`** for access JWT, **`7 days`** sliding refresh TTL, and **`30 days`** maximum absolute session age before forced re-login.
3. **V1 Password Recovery Delivery Mechanism:** Because no SMTP/email service is provisioned yet, confirm whether V1 launches as **operator CLI password reset only** until an SMTP/transactional email provider is configured, or prioritize configuring an SMTP provider as part of `AUTH-02`.
4. **User Onboarding Mode in V1:** Confirm **admin-provisioned / invite-only** membership creation (`POST /api/v1/tenants/members`) with **public self-registration disabled** in V1.
5. **Same-Origin Proxy Topology in Production:** Confirm that production deployment places TanStack Start and FastAPI under a single HTTPS origin (e.g. `https://app.example.com` routing `/api/*` to FastAPI) so `SameSite=Lax` `HttpOnly` refresh cookies work natively without cross-site cookie workarounds.

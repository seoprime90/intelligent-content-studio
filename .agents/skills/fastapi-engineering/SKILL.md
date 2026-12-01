---
name: fastapi-engineering
description: >-
  Guides Python 3.13+ FastAPI backend development in `backend/src/icpe/`. Use when
  creating or modifying API v1 routers, Pydantic schemas, dependency wiring,
  async services, authentication dependencies, or backend unit/integration tests.
---

# FastAPI Engineering

## Scope & Responsibilities
- Covers `backend/src/icpe/main.py`, `config.py`, `api/deps.py`, `api/v1/*`, `schemas/*`, `services/*`, `repositories/*`, and `security/*`.
- Enforces clean layering: Router -> Dependency (`TenantContext`, `AsyncSession`) -> Service -> Repository -> ORM/Adapter.

## When to Use
- Adding or modifying `/api/v1/*` endpoints, Pydantic v2 request/response models, or `Settings` fields.
- Updating `CredentialVault`, JWT/dev-header auth, or FastAPI dependency injection.

## Engineering Standards
- Python 3.13+ with strict `mypy` (`strict = true`, `pydantic.mypy`) and `ruff` (`E, F, I, UP, B, SIM`, line length 100) defined in `backend/pyproject.toml`.
- Keep HTTP concerns (status codes, header parsing, `Depends`) inside `api/v1/*` and `api/deps.py`; keep domain logic inside `services/*`.
- Use `httpx.AsyncClient` with explicit timeouts (`settings.integration_timeout_seconds`) and injectable client parameters for testability (`respx`).
- Emit `DomainEventType` events via `event_bus` for state transitions (`sync`, `intent`, `clusters`, `analysis`).

## Implementation Procedures
1. Add or update Pydantic v2 schemas in `backend/src/icpe/schemas/`.
2. Implement data access in `backend/src/icpe/repositories/` scoped by `tenant_id`.
3. Implement orchestration in `backend/src/icpe/services/` and wire factories in `backend/src/icpe/api/deps.py`.
4. Register routes in `backend/src/icpe/api/v1/` and attach to `backend/src/icpe/api/router.py`.

## Testing Requirements
- Run from `backend/`:
  - `uv run ruff check src tests`
  - `uv run mypy src`
  - `uv run pytest` (uses `aiosqlite` / mocked `httpx` via `respx` in `backend/tests/`)
- Include tests for `bearer_jwt` enforcement, cross-tenant `404`/`403` isolation, and validation conflict handling.

## Security Constraints
- `ICPE_ENV=production` must reject `ICPE_AUTH_MODE=dev_header` (enforced in `security/auth.py`).
- Encrypt integration secrets via `CredentialVault.encrypt_dict` and return only `CredentialVault.redact_summary` in responses.
- Never log raw passwords, tokens, API keys, or service-account private keys.

## References
- [backend/pyproject.toml](../../../backend/pyproject.toml)
- [backend/src/icpe/api/deps.py](../../../backend/src/icpe/api/deps.py)
- [backend/src/icpe/security/auth.py](../../../backend/src/icpe/security/auth.py)
- [backend/tests/conftest.py](../../../backend/tests/conftest.py)

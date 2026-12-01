---
name: postgresql-engineering
description: >-
  Guides PostgreSQL 17 schema modeling, SQLAlchemy 2.0 async ORM, Alembic
  migrations, and least-privilege database inspection in ICPE. Use when editing
  models, writing migrations, debugging queries, or inspecting `icpe_dev`.
---

# PostgreSQL Engineering

## Scope & Responsibilities
- Covers `backend/src/icpe/db/` (`base.py`, `session.py`, `models.py`, `ai_models.py`), `backend/alembic/`, and `docker-compose.dev.yml` (`icpe-dev-postgres` on port `5433`).
- Governs safe database inspection via PostgreSQL MCP (`icpe_mcp_readonly`).

## When to Use
- Adding/modifying SQLAlchemy models, indexes, unique constraints, or Alembic revisions.
- Inspecting schema state, query plans, or multi-tenant query filtering in `icpe_dev`.

## Engineering Standards
- All domain tables inherit `TenantScopedMixin` (`tenant_id`) and `TimestampMixin`; site-owned tables cascade on `sites.id` (`ondelete="CASCADE"`).
- Use `JSONVariant` (`db/base.py`) so ORM models work across PostgreSQL (`JSONB`) in dev/prod and SQLite (`aiosqlite`) in unit tests.
- Enforce invariants with partial unique indexes where needed (e.g., max one non-rejected `primary` keyword per page in `page_keywords`, multi-period `keyword_metrics` uniqueness).
- Never create `supabase/migrations/` or `drizzle/` files; all schema changes belong in `backend/alembic/versions/`.

## Implementation Procedures
1. Update ORM models in `backend/src/icpe/db/models.py` or `ai_models.py`.
2. Generate or author migration in `backend/alembic/versions/`:
   - `cd backend && uv run alembic revision --autogenerate -m "<slug>"`
   - Review generated SQL/indexes carefully before applying.
3. Apply and verify locally: `cd backend && uv run alembic upgrade head`.
4. Use PostgreSQL MCP (`icpe_mcp_readonly`, `default_transaction_read_only = ON`) for read-only inspection; never point MCP at production databases.

## Testing Requirements
- Verify forward migration on `icpe_dev` (`uv run alembic upgrade head`) and test round-trip queries via `uv run pytest`.
- Verify tenant filtering (`tenant_id`) in all repository queries (`backend/tests/test_tenant_isolation.py`).

## Security Constraints
- MCP database access defaults strictly to `icpe_mcp_readonly` (`SELECT` only, `statement_timeout = '10s'`).
- Enable write operations only through an explicitly authorized development role (`icpe_mcp_dev_rw`), never in shared or production environments.
- Never hardcode database credentials in JSON configs or Git; load `ICPE_MCP_DB_URL` / `DATABASE_URL` from gitignored `.env`.

## References
- [backend/alembic/env.py](../../../backend/alembic/env.py)
- [backend/src/icpe/db/models.py](../../../backend/src/icpe/db/models.py)
- [backend/src/icpe/db/ai_models.py](../../../backend/src/icpe/db/ai_models.py)
- [docs/adr/ADR-002-backend-multitenancy.md](../../../docs/adr/ADR-002-backend-multitenancy.md)

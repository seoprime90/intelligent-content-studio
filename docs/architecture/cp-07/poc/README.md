# CP07-PR1 Checkpointer PoC Harness (Isolated)

This standalone test harness reproduces the **HIGH-01** validation of `TenantPostgresCheckpointSaver(BaseCheckpointSaver)` against PostgreSQL 17 with `ENABLE` + `FORCE ROW LEVEL SECURITY` and a non-owner `NOBYPASSRLS` runtime role, **without** modifying `backend/pyproject.toml` or `backend/uv.lock`.

## Prerequisites
- PostgreSQL 17 running on `localhost:5433` (e.g., `docker compose -f docker-compose.dev.yml up -d postgres`) with database `icpe_test` (`PG_ADMIN_URL` / `PG_RUNTIME_URL` configurable in `test_langgraph_checkpointer_poc.py`).
- Python 3.13 + `uv`.

## Isolated Setup & Run Commands

```bash
uv venv /tmp/lg-poc-venv --python 3.13
uv pip install --python /tmp/lg-poc-venv/bin/python \
  "langgraph==1.0.5" \
  "langgraph-checkpoint==3.0.1" \
  "sqlalchemy[asyncio]>=2.0.36" \
  "asyncpg>=0.30.0" \
  "pytest>=8.0.0" \
  "pytest-asyncio>=0.24.0"

/tmp/lg-poc-venv/bin/pytest docs/architecture/cp-07/poc/test_langgraph_checkpointer_poc.py -v
```

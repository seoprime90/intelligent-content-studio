"""PostgreSQL Row-Level Security and read-only MCP role enforcement tests."""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession


@pytest.mark.asyncio
async def test_rls_fail_closed_and_tenant_scoped_for_non_owner_role(
    db_session: AsyncSession,
) -> None:
    # Seed two tenants' sites as owner
    await db_session.execute(
        text(
            "INSERT INTO tenants (id, name, status) VALUES "
            "('t-rls-1', 'T1', 'active'), ('t-rls-2', 'T2', 'active')"
        )
    )
    await db_session.execute(
        text(
            "INSERT INTO sites "
            "(id, tenant_id, name, domain, base_url, cms_type, language, status) VALUES "
            "('s-rls-1', 't-rls-1', 'Site 1', 'rls1.example', 'https://rls1.example', "
            "'wordpress', 'fa', 'active'), "
            "('s-rls-2', 't-rls-2', 'Site 2', 'rls2.example', 'https://rls2.example', "
            "'wordpress', 'fa', 'active')"
        )
    )
    await db_session.execute(text("ALTER TABLE sites ENABLE ROW LEVEL SECURITY"))
    await db_session.execute(text("DROP POLICY IF EXISTS sites_tenant_isolation ON sites"))
    await db_session.execute(
        text(
            "CREATE POLICY sites_tenant_isolation ON sites FOR SELECT "
            "USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''))"
        )
    )
    await db_session.execute(
        text(
            "DO $$ BEGIN "
            "IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_test_ro') THEN "
            "CREATE ROLE icpe_test_ro NOLOGIN NOSUPERUSER NOBYPASSRLS; "
            "END IF; END $$;"
        )
    )
    await db_session.execute(text("GRANT USAGE ON SCHEMA public TO icpe_test_ro"))
    await db_session.execute(text("GRANT SELECT ON sites TO icpe_test_ro"))
    await db_session.commit()

    # Switch to unprivileged non-owner role inside transaction
    await db_session.execute(text("SET LOCAL ROLE icpe_test_ro"))

    # 1. Fail-closed: no app.current_tenant_id -> 0 rows visible
    no_ctx = (await db_session.execute(text("SELECT id FROM sites"))).scalars().all()
    assert no_ctx == []

    # 2. Scoped to t-rls-1 -> only t-rls-1 visible
    await db_session.execute(text("SET LOCAL app.current_tenant_id = 't-rls-1'"))
    scoped_rows = (await db_session.execute(text("SELECT id FROM sites"))).scalars().all()
    assert scoped_rows == ["s-rls-1"]

    # 3. Cannot mutate data
    with pytest.raises(DBAPIError):
        await db_session.execute(text("DELETE FROM sites"))
    await db_session.rollback()

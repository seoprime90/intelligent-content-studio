"""PostgreSQL Alembic 0004 migration, RLS, and non-owner NOBYPASSRLS role tests."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from icpe.config import derive_sync_database_url, get_settings

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return cfg


def _derived_test_db_urls(base_async_url: str, suffix: str) -> tuple[str, str, str, str]:
    parsed = make_url(base_async_url)
    base_db = parsed.database or "icpe_test"
    isolated_db = f"{base_db}_{suffix}_test"
    admin_sync_url = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
    mig_async_url = parsed.set(database=isolated_db).render_as_string(hide_password=False)
    mig_sync_url = derive_sync_database_url(mig_async_url)
    return isolated_db, admin_sync_url, mig_async_url, mig_sync_url


@asynccontextmanager
async def _isolated_alembic_db(
    base_async_url: str,
    suffix: str,
    *,
    owner: str | None = None,
    target_revision: str = "head",
) -> AsyncIterator[tuple[str, str, str]]:
    isolated_db, admin_sync_url, mig_async_url, mig_sync_url = _derived_test_db_urls(
        base_async_url, suffix
    )

    def _create_and_migrate() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")
            owner_clause = f" OWNER {owner}" if owner else ""
            conn.execute(f"CREATE DATABASE {isolated_db}{owner_clause}")

        prev_db_url = os.environ.get("DATABASE_URL")
        prev_sync_url = os.environ.get("DATABASE_URL_SYNC")
        try:
            os.environ["DATABASE_URL"] = mig_async_url
            os.environ["DATABASE_URL_SYNC"] = mig_sync_url
            get_settings.cache_clear()
            command.upgrade(_alembic_config(), target_revision)
        finally:
            if prev_db_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = prev_db_url
            if prev_sync_url is None:
                os.environ.pop("DATABASE_URL_SYNC", None)
            else:
                os.environ["DATABASE_URL_SYNC"] = prev_sync_url
            get_settings.cache_clear()

    def _drop_db() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")

    await asyncio.to_thread(_create_and_migrate)
    try:
        yield isolated_db, mig_async_url, mig_sync_url
    finally:
        await asyncio.to_thread(_drop_db)


def _run_alembic(mig_async_url: str, mig_sync_url: str, action: str, revision: str) -> None:
    prev_db_url = os.environ.get("DATABASE_URL")
    prev_sync_url = os.environ.get("DATABASE_URL_SYNC")
    try:
        os.environ["DATABASE_URL"] = mig_async_url
        os.environ["DATABASE_URL_SYNC"] = mig_sync_url
        get_settings.cache_clear()
        cfg = _alembic_config()
        if action == "upgrade":
            command.upgrade(cfg, revision)
        elif action == "downgrade":
            command.downgrade(cfg, revision)
        else:
            raise ValueError(f"Unsupported action: {action}")
    finally:
        if prev_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_db_url
        if prev_sync_url is None:
            os.environ.pop("DATABASE_URL_SYNC", None)
        else:
            os.environ["DATABASE_URL_SYNC"] = prev_sync_url
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_migration_0004_upgrade_downgrade_reupgrade_and_non_createrole_migrator(
    test_db_url: str,
) -> None:
    # 1. Full upgrade -> downgrade to 0003 -> re-upgrade -> downgrade to base -> re-upgrade
    async with _isolated_alembic_db(test_db_url, "mig_cycle") as (
        _db_name,
        mig_async_url,
        mig_sync_url,
    ):
        engine = create_async_engine(mig_async_url, future=True)
        try:
            async with engine.connect() as conn:
                auth_tables = (
                    (
                        await conn.execute(
                            text(
                                "SELECT tablename FROM pg_tables "
                                "WHERE schemaname = 'public' "
                                "AND tablename IN ("
                                "'users', 'tenant_memberships', 'refresh_tokens', "
                                "'tenant_invitations', 'auth_security_events', "
                                "'external_identities')"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert set(auth_tables) == {
                    "users",
                    "tenant_memberships",
                    "refresh_tokens",
                    "tenant_invitations",
                    "auth_security_events",
                    "external_identities",
                }
                sites_cmd = (
                    await conn.execute(
                        text(
                            "SELECT cmd FROM pg_policies "
                            "WHERE schemaname = 'public' AND tablename = 'sites' "
                            "AND policyname = 'sites_tenant_isolation'"
                        )
                    )
                ).scalar_one()
                assert sites_cmd == "ALL"

            await asyncio.to_thread(
                _run_alembic, mig_async_url, mig_sync_url, "downgrade", "0003_rls_and_mcp"
            )
            async with engine.connect() as conn:
                remaining = (
                    (
                        await conn.execute(
                            text(
                                "SELECT tablename FROM pg_tables "
                                "WHERE schemaname = 'public' AND tablename = 'users'"
                            )
                        )
                    )
                    .scalars()
                    .all()
                )
                assert remaining == []
                sites_cmd_0003 = (
                    await conn.execute(
                        text(
                            "SELECT cmd FROM pg_policies "
                            "WHERE schemaname = 'public' AND tablename = 'sites' "
                            "AND policyname = 'sites_tenant_isolation'"
                        )
                    )
                ).scalar_one()
                assert sites_cmd_0003 == "SELECT"

            await asyncio.to_thread(_run_alembic, mig_async_url, mig_sync_url, "upgrade", "head")
            await asyncio.to_thread(_run_alembic, mig_async_url, mig_sync_url, "downgrade", "base")
            await asyncio.to_thread(_run_alembic, mig_async_url, mig_sync_url, "upgrade", "head")
        finally:
            await engine.dispose()

    # 2. Simulated production non-CREATEROLE migrator with pre-provisioned runtime roles
    parsed = make_url(test_db_url)
    admin_sync_url = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
    non_creator_role = "icpe_test_mig_nocreate"

    def _ensure_non_creator_role() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(
                f"""
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '{non_creator_role}') THEN
                        CREATE ROLE {non_creator_role}
                            LOGIN PASSWORD 'icpe_test_mig_pw'
                            NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
                    END IF;
                END $$;
                """
            )

    def _drop_non_creator_role() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP ROLE IF EXISTS {non_creator_role}")

    await asyncio.to_thread(_ensure_non_creator_role)
    try:
        migrator_async_url = parsed.set(
            username=non_creator_role,
            password="icpe_test_mig_pw",
        ).render_as_string(hide_password=False)
        isolated_db, _, mig_async_url, mig_sync_url = _derived_test_db_urls(
            migrator_async_url, "nocreate"
        )

        def _create_owned_db_and_test() -> None:
            with psycopg.connect(admin_sync_url, autocommit=True) as conn:
                conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")
                conn.execute(f"CREATE DATABASE {isolated_db} OWNER {non_creator_role}")

            _run_alembic(mig_async_url, mig_sync_url, "upgrade", "head")
            _run_alembic(mig_async_url, mig_sync_url, "downgrade", "0003_rls_and_mcp")
            _run_alembic(mig_async_url, mig_sync_url, "upgrade", "head")

        try:
            await asyncio.to_thread(_create_owned_db_and_test)
        finally:

            def _drop_owned_db() -> None:
                with psycopg.connect(admin_sync_url, autocommit=True) as conn:
                    conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")

            await asyncio.to_thread(_drop_owned_db)
    finally:
        await asyncio.to_thread(_drop_non_creator_role)


@pytest.mark.asyncio
async def test_rls_and_role_privilege_boundaries_with_nobyppassrls(
    test_db_url: str,
) -> None:
    async with _isolated_alembic_db(test_db_url, "rls_roles") as (
        _db_name,
        mig_async_url,
        _mig_sync_url,
    ):
        engine = create_async_engine(mig_async_url, future=True)
        factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
        try:
            async with factory() as session:
                # Verify all separated roles are NOSUPERUSER and NOBYPASSRLS
                role_flags = (
                    await session.execute(
                        text(
                            "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles "
                            "WHERE rolname IN "
                            "('icpe_app_runtime', 'icpe_auth_lookup', 'icpe_mcp_readonly') "
                            "ORDER BY rolname"
                        )
                    )
                ).all()
                assert role_flags == [
                    ("icpe_app_runtime", False, False),
                    ("icpe_auth_lookup", False, False),
                    ("icpe_mcp_readonly", False, False),
                ]

                # Seed multi-tenant data as table owner
                await session.execute(
                    text(
                        "INSERT INTO tenants (id, name, status) VALUES "
                        "('t-rls-1', 'T1', 'active'), ('t-rls-2', 'T2', 'active')"
                    )
                )
                await session.execute(
                    text(
                        "INSERT INTO users (id, email, display_name, status, "
                        "is_platform_admin, must_change_password, token_version, "
                        "failed_login_attempts) VALUES "
                        "('u-rls-1', 'u1@example.com', 'U1', 'active', false, false, 1, 0), "
                        "('u-rls-2', 'u2@example.com', 'U2', 'active', false, false, 1, 0)"
                    )
                )
                await session.execute(
                    text(
                        "INSERT INTO tenant_memberships "
                        "(id, user_id, tenant_id, role, status, is_default) VALUES "
                        "('m-rls-1', 'u-rls-1', 't-rls-1', 'admin', 'active', true), "
                        "('m-rls-2', 'u-rls-2', 't-rls-2', 'admin', 'active', true)"
                    )
                )
                await session.execute(
                    text(
                        "INSERT INTO sites "
                        "(id, tenant_id, name, domain, base_url, cms_type, language, status) "
                        "VALUES "
                        "('s-rls-1', 't-rls-1', 'Site 1', 'rls1.example', 'https://rls1.example', "
                        "'wordpress', 'fa', 'active'), "
                        "('s-rls-2', 't-rls-2', 'Site 2', 'rls2.example', 'https://rls2.example', "
                        "'wordpress', 'fa', 'active')"
                    )
                )
                await session.execute(
                    text(
                        "INSERT INTO site_integrations "
                        "(id, tenant_id, site_id, provider, status, config_json, "
                        "encrypted_credentials) VALUES "
                        "('si-rls-1', 't-rls-1', 's-rls-1', 'wordpress', 'connected', "
                        "'{}'::jsonb, 'gAAAAAB-secret')"
                    )
                )
                await session.execute(
                    text(
                        "INSERT INTO ai_providers "
                        "(id, tenant_id, vendor, name, adapter_type, base_url, is_enabled, "
                        "health_status, failure_count, config_json, encrypted_credentials) VALUES "
                        "('ap-rls-1', 't-rls-1', 'openai', 'OpenAI', 'openai', "
                        "'https://api.openai.com/v1', true, 'healthy', 0, '{}'::jsonb, "
                        "'gAAAAAB-ai-secret')"
                    )
                )
                await session.execute(
                    text(
                        "INSERT INTO auth_security_events "
                        "(id, event_type, tenant_id, user_id, details_json) VALUES "
                        "('ev-rls-1', 'auth.seed', 't-rls-1', 'u-rls-1', '{}'::jsonb)"
                    )
                )
                await session.commit()

                # 1. icpe_app_runtime checks
                await _verify_app_runtime_isolation(session)

                # 2. Pooled connection bleed check: fresh transaction after t1 commit has 0 rows
                await session.execute(text("SET LOCAL ROLE icpe_app_runtime"))
                bleed_rows = (await session.execute(text("SELECT id FROM sites"))).scalars().all()
                assert bleed_rows == []
                await session.rollback()

                # 3. icpe_auth_lookup checks
                await _verify_auth_lookup_isolation(session)

                # 4. Append-only auth_security_events owner-level trigger checks
                for owner_stmt in (
                    "UPDATE auth_security_events SET event_type = 'tampered' WHERE id = 'ev-rls-1'",
                    "DELETE FROM auth_security_events WHERE id = 'ev-rls-1'",
                    "TRUNCATE auth_security_events",
                ):
                    with pytest.raises(DBAPIError):
                        await session.execute(text(owner_stmt))
                    await session.rollback()

                # 5. icpe_mcp_readonly checks
                await _verify_mcp_readonly_isolation(session)
        finally:
            await engine.dispose()


async def _verify_app_runtime_isolation(session: AsyncSession) -> None:
    await session.execute(text("SET LOCAL ROLE icpe_app_runtime"))

    # Missing tenant context -> 0 rows on SELECT/UPDATE/DELETE, 42501 on INSERT
    assert (await session.execute(text("SELECT id FROM sites"))).scalars().all() == []
    assert (await session.execute(text("SELECT id FROM tenants"))).scalars().all() == []
    upd_none = await session.execute(text("UPDATE sites SET name = 'NoCtx'"))
    assert upd_none.rowcount == 0
    del_none = await session.execute(text("DELETE FROM sites"))
    assert del_none.rowcount == 0

    with pytest.raises(DBAPIError):
        await session.execute(
            text(
                "INSERT INTO sites "
                "(id, tenant_id, name, domain, base_url, cms_type, language, status) VALUES "
                "('s-noctx', 't-rls-1', 'NoCtx', 'noctx.example', 'https://noctx.example', "
                "'wordpress', 'fa', 'active')"
            )
        )
    await session.rollback()

    # Scoped to t-rls-1 -> full CRUD within t-rls-1, cross-tenant blocked
    await session.execute(text("SET LOCAL ROLE icpe_app_runtime"))
    await session.execute(text("SELECT set_config('app.current_tenant_id', 't-rls-1', true)"))
    assert (await session.execute(text("SELECT id FROM tenants"))).scalars().all() == ["t-rls-1"]
    assert (await session.execute(text("SELECT id FROM sites"))).scalars().all() == ["s-rls-1"]

    # Cross-tenant UPDATE/DELETE affects 0 rows
    upd_other = await session.execute(text("UPDATE sites SET name = 'Cross' WHERE id = 's-rls-2'"))
    assert upd_other.rowcount == 0
    del_other = await session.execute(text("DELETE FROM sites WHERE id = 's-rls-2'"))
    assert del_other.rowcount == 0

    # Valid t-rls-1 INSERT/UPDATE/DELETE succeeds
    await session.execute(
        text(
            "INSERT INTO sites "
            "(id, tenant_id, name, domain, base_url, cms_type, language, status) VALUES "
            "('s-rls-1b', 't-rls-1', 'Site 1B', 'rls1b.example', 'https://rls1b.example', "
            "'wordpress', 'fa', 'active')"
        )
    )
    await session.execute(text("UPDATE sites SET name = 'Site 1B Updated' WHERE id = 's-rls-1b'"))
    await session.execute(text("DELETE FROM sites WHERE id = 's-rls-1b'"))

    # Cross-tenant INSERT or tenant_id reassignment fails WITH CHECK (42501)
    for bad_sql in (
        "INSERT INTO sites "
        "(id, tenant_id, name, domain, base_url, cms_type, language, status) VALUES "
        "('s-cross', 't-rls-2', 'Cross', 'cross.example', 'https://cross.example', "
        "'wordpress', 'fa', 'active')",
        "UPDATE sites SET tenant_id = 't-rls-2' WHERE id = 's-rls-1'",
    ):
        await session.execute(text("SAVEPOINT sp_app_err"))
        with pytest.raises(DBAPIError):
            await session.execute(text(bad_sql))
        await session.execute(text("ROLLBACK TO SAVEPOINT sp_app_err"))

    # Denied writes on tenants and denied SELECT on all 6 auth tables
    for denied_sql in (
        "INSERT INTO tenants (id, name, status) VALUES ('t-hack', 'Hack', 'active')",
        "SELECT id FROM users",
        "SELECT id FROM tenant_memberships",
        "SELECT id FROM refresh_tokens",
        "SELECT id FROM tenant_invitations",
        "SELECT id FROM auth_security_events",
        "SELECT id FROM external_identities",
    ):
        await session.execute(text("SAVEPOINT sp_app_denied"))
        with pytest.raises(DBAPIError):
            await session.execute(text(denied_sql))
        await session.execute(text("ROLLBACK TO SAVEPOINT sp_app_denied"))

    await session.commit()


async def _verify_auth_lookup_isolation(session: AsyncSession) -> None:
    await session.execute(text("SET LOCAL ROLE icpe_auth_lookup"))

    # Neither app.current_tenant_id nor app.current_user_id set -> tenants fails closed
    assert (await session.execute(text("SELECT id FROM tenants"))).scalars().all() == []
    await session.execute(text("SAVEPOINT sp_auth_nocontext"))
    with pytest.raises(DBAPIError):
        await session.execute(
            text("INSERT INTO tenants (id, name, status) VALUES ('t-unauth', 'Unauth', 'active')")
        )
    await session.execute(text("ROLLBACK TO SAVEPOINT sp_auth_nocontext"))

    # Scoped by app.current_user_id -> sees only tenants where user holds membership
    await session.execute(text("SELECT set_config('app.current_user_id', 'u-rls-1', true)"))
    assert (await session.execute(text("SELECT id FROM tenants"))).scalars().all() == ["t-rls-1"]

    # Scoped by app.current_tenant_id -> bootstrap INSERT allowed for that tenant only
    await session.execute(text("SELECT set_config('app.current_tenant_id', 't-rls-3', true)"))
    await session.execute(
        text("INSERT INTO tenants (id, name, status) VALUES ('t-rls-3', 'T3', 'active')")
    )
    await session.execute(text("SAVEPOINT sp_auth_mismatch"))
    with pytest.raises(DBAPIError):
        await session.execute(
            text("INSERT INTO tenants (id, name, status) VALUES ('t-rls-4', 'T4', 'active')")
        )
    await session.execute(text("ROLLBACK TO SAVEPOINT sp_auth_mismatch"))

    # DELETE on tenants denied
    await session.execute(text("SAVEPOINT sp_auth_del_tenant"))
    with pytest.raises(DBAPIError):
        await session.execute(text("DELETE FROM tenants WHERE id = 't-rls-3'"))
    await session.execute(text("ROLLBACK TO SAVEPOINT sp_auth_del_tenant"))

    # Domain tables completely denied
    for domain_tbl in ("sites", "site_integrations", "ai_providers", "keywords", "content_pages"):
        await session.execute(text("SAVEPOINT sp_auth_domain"))
        with pytest.raises(DBAPIError):
            await session.execute(text(f"SELECT id FROM {domain_tbl}"))
        await session.execute(text("ROLLBACK TO SAVEPOINT sp_auth_domain"))

    # Append-only auth_security_events: INSERT allowed, UPDATE/DELETE blocked
    await session.execute(
        text(
            "INSERT INTO auth_security_events (id, event_type, details_json) "
            "VALUES ('ev-rls-2', 'auth.login.failed', '{}'::jsonb)"
        )
    )
    for mutate_sql in (
        "UPDATE auth_security_events SET event_type = 'tampered' WHERE id = 'ev-rls-2'",
        "DELETE FROM auth_security_events WHERE id = 'ev-rls-2'",
    ):
        await session.execute(text("SAVEPOINT sp_auth_ev"))
        with pytest.raises(DBAPIError):
            await session.execute(text(mutate_sql))
        await session.execute(text("ROLLBACK TO SAVEPOINT sp_auth_ev"))

    await session.rollback()


async def _verify_mcp_readonly_isolation(session: AsyncSession) -> None:
    await session.execute(text("SET LOCAL ROLE icpe_mcp_readonly"))
    await session.execute(text("SELECT set_config('app.current_tenant_id', 't-rls-1', true)"))

    # Non-credential column reads work within tenant scope
    assert (await session.execute(text("SELECT id FROM site_integrations"))).scalars().all() == [
        "si-rls-1"
    ]
    assert (await session.execute(text("SELECT id FROM ai_providers"))).scalars().all() == [
        "ap-rls-1"
    ]

    # Credential columns, auth tables, and writes are all denied
    for denied_sql in (
        "SELECT encrypted_credentials FROM site_integrations",
        "SELECT encrypted_credentials FROM ai_providers",
        "SELECT id FROM users",
        "SELECT id FROM tenant_memberships",
        "SELECT id FROM refresh_tokens",
        "SELECT id FROM tenant_invitations",
        "SELECT id FROM auth_security_events",
        "SELECT id FROM external_identities",
        "DELETE FROM sites",
    ):
        await session.execute(text("SAVEPOINT sp_mcp_denied"))
        with pytest.raises(DBAPIError):
            await session.execute(text(denied_sql))
        await session.execute(text("ROLLBACK TO SAVEPOINT sp_mcp_denied"))

    await session.rollback()


@pytest.mark.asyncio
async def test_downgrade_0004_to_0003_restores_exact_mcp_privileges(
    test_db_url: str,
) -> None:
    parsed = make_url(test_db_url)
    admin_sync_url = parsed.set(drivername="postgresql").render_as_string(hide_password=False)

    def _ensure_mcp_role() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                        CREATE ROLE icpe_mcp_readonly
                            NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS;
                    END IF;
                END $$;
                """
            )

    await asyncio.to_thread(_ensure_mcp_role)

    async with _isolated_alembic_db(
        test_db_url,
        "downgrade_privs",
        target_revision="0003_rls_and_mcp",
    ) as (
        _db_name,
        mig_async_url,
        mig_sync_url,
    ):
        engine = create_async_engine(mig_async_url, future=True)
        factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
        try:
            async with factory() as session:
                baseline_tbl_privs = (
                    await session.execute(
                        text(
                            "SELECT table_name, privilege_type "
                            "FROM information_schema.table_privileges "
                            "WHERE table_schema = 'public' AND grantee = 'icpe_mcp_readonly' "
                            "ORDER BY table_name, privilege_type"
                        )
                    )
                ).all()
                baseline_col_privs = (
                    await session.execute(
                        text(
                            "SELECT table_name, column_name, privilege_type "
                            "FROM information_schema.column_privileges "
                            "WHERE table_schema = 'public' AND grantee = 'icpe_mcp_readonly' "
                            "ORDER BY table_name, column_name, privilege_type"
                        )
                    )
                ).all()
                assert baseline_tbl_privs == []
                assert len(baseline_col_privs) == 25
                assert (
                    "site_integrations",
                    "encrypted_credentials",
                    "SELECT",
                ) not in baseline_col_privs
                assert ("ai_providers", "encrypted_credentials", "SELECT") not in baseline_col_privs

            # Upgrade to 0004 and confirm table-level SELECT grants were added
            await asyncio.to_thread(_run_alembic, mig_async_url, mig_sync_url, "upgrade", "head")
            async with factory() as session:
                upgraded_tbl_privs = (
                    await session.execute(
                        text(
                            "SELECT table_name, privilege_type "
                            "FROM information_schema.table_privileges "
                            "WHERE table_schema = 'public' AND grantee = 'icpe_mcp_readonly' "
                            "ORDER BY table_name, privilege_type"
                        )
                    )
                ).all()
                assert ("tenants", "SELECT") in upgraded_tbl_privs
                assert ("sites", "SELECT") in upgraded_tbl_privs
                assert ("ai_capabilities", "SELECT") in upgraded_tbl_privs

            # Downgrade back to 0003 and verify exact privilege restoration
            await asyncio.to_thread(
                _run_alembic, mig_async_url, mig_sync_url, "downgrade", "0003_rls_and_mcp"
            )
            async with factory() as session:
                downgraded_tbl_privs = (
                    await session.execute(
                        text(
                            "SELECT grantee, table_name, privilege_type "
                            "FROM information_schema.table_privileges "
                            "WHERE table_schema = 'public' "
                            "AND grantee IN "
                            "('icpe_mcp_readonly', 'icpe_app_runtime', 'icpe_auth_lookup') "
                            "ORDER BY grantee, table_name, privilege_type"
                        )
                    )
                ).all()
                assert downgraded_tbl_privs == []

                downgraded_col_privs = (
                    await session.execute(
                        text(
                            "SELECT table_name, column_name, privilege_type "
                            "FROM information_schema.column_privileges "
                            "WHERE table_schema = 'public' AND grantee = 'icpe_mcp_readonly' "
                            "ORDER BY table_name, column_name, privilege_type"
                        )
                    )
                ).all()
                assert downgraded_col_privs == baseline_col_privs

                # Seed data and verify effective runtime permissions under 0003
                await session.execute(
                    text("INSERT INTO tenants (id, name, status) VALUES ('t-dg-1', 'DG', 'active')")
                )
                await session.execute(
                    text(
                        "INSERT INTO sites "
                        "(id, tenant_id, name, domain, base_url, cms_type, language, status) "
                        "VALUES ('s-dg-1', 't-dg-1', 'DG Site', 'dg.example', "
                        "'https://dg.example', 'wordpress', 'fa', 'active')"
                    )
                )
                await session.execute(
                    text(
                        "INSERT INTO site_integrations "
                        "(id, tenant_id, site_id, provider, status, config_json, "
                        "encrypted_credentials) VALUES "
                        "('si-dg-1', 't-dg-1', 's-dg-1', 'wordpress', 'connected', "
                        "'{}'::jsonb, 'gAAAAAB-dg-secret')"
                    )
                )
                await session.execute(
                    text(
                        "INSERT INTO ai_providers "
                        "(id, tenant_id, vendor, name, adapter_type, base_url, is_enabled, "
                        "health_status, failure_count, config_json, encrypted_credentials) VALUES "
                        "('ap-dg-1', 't-dg-1', 'openai', 'OpenAI', 'openai', "
                        "'https://api.openai.com/v1', true, 'healthy', 0, '{}'::jsonb, "
                        "'gAAAAAB-dg-ai-secret')"
                    )
                )
                await session.commit()

                await session.execute(text("SET LOCAL ROLE icpe_mcp_readonly"))
                await session.execute(
                    text("SELECT set_config('app.current_tenant_id', 't-dg-1', true)")
                )

                # 0003 column-level SELECT on site_integrations & ai_providers remains intact
                assert (
                    await session.execute(text("SELECT id FROM site_integrations"))
                ).scalars().all() == ["si-dg-1"]
                assert (
                    await session.execute(text("SELECT id FROM ai_providers"))
                ).scalars().all() == ["ap-dg-1"]

                # All 0004-added table-level reads, credential columns, and writes must fail
                for denied_sql in (
                    "SELECT id FROM tenants",
                    "SELECT id FROM ai_capabilities",
                    "SELECT id FROM sites",
                    "SELECT id FROM keywords",
                    "SELECT id FROM content_pages",
                    "SELECT encrypted_credentials FROM site_integrations",
                    "SELECT encrypted_credentials FROM ai_providers",
                    "DELETE FROM site_integrations",
                    "UPDATE ai_providers SET name = 'x'",
                ):
                    await session.execute(text("SAVEPOINT sp_dg_mcp"))
                    with pytest.raises(DBAPIError):
                        await session.execute(text(denied_sql))
                    await session.execute(text("ROLLBACK TO SAVEPOINT sp_dg_mcp"))

                await session.rollback()

                await session.execute(text("SET LOCAL ROLE icpe_app_runtime"))
                with pytest.raises(DBAPIError):
                    await session.execute(text("SELECT id FROM sites"))
                await session.rollback()
        finally:
            await engine.dispose()

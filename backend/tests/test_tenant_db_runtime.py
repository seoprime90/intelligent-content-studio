"""Tenant runtime dependency ordering and PostgreSQL RLS behavior (AUTH-05)."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from fastapi import HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from icpe.ai.capabilities import CapabilityRegistry
from icpe.config import derive_sync_database_url, get_settings
from icpe.db import session as db_session_module
from icpe.db.session import open_tenant_session
from icpe.main import create_app
from icpe.security.auth import (
    TenantContext,
    get_auth_db,
    get_authoritative_tenant_context,
    get_db,
    get_tenant_context,
    get_tenant_db,
)
from icpe.security.tokens import Ed25519KeyRing

BACKEND_DIR = Path(__file__).resolve().parents[1]


def _dependency_nodes(node: Any) -> list[Any]:
    return [node, *(child for dep in node.dependencies for child in _dependency_nodes(dep))]


def test_routes_use_separate_auth_health_and_tenant_pools() -> None:
    routes: list[tuple[str, Any]] = []
    for route in create_app().routes:
        contexts = getattr(route, "effective_route_contexts", None)
        if contexts is not None:
            routes.extend(
                (context.path, context)
                for context in contexts()
                if getattr(context, "path", "").startswith("/api/v1/")
            )
        elif getattr(route, "dependant", None) is not None and getattr(
            route, "path", ""
        ).startswith("/api/v1/"):
            routes.append((route.path, route))
    assert routes
    assert len(routes) == 125
    for path, route in routes:
        nodes = _dependency_nodes(route.dependant)
        calls = [node.call for node in nodes]
        if path.startswith("/api/v1/health"):
            assert get_tenant_db not in calls
            assert get_auth_db not in calls
            if path != "/api/v1/health/live":
                assert get_db in calls
        elif path.startswith("/api/v1/auth") or (
            path.startswith("/api/v1/tenants") and not path.startswith("/api/v1/tenants/settings")
        ):
            assert get_auth_db in calls
            assert get_db not in calls
            assert get_tenant_db not in calls
        elif path == "/api/v1/ai/capabilities":
            assert get_db not in calls
            assert get_auth_db in calls
            assert get_tenant_db not in calls
        else:
            direct_dependencies = route.dependant.dependencies
            assert get_tenant_db in calls, path
            for node in direct_dependencies:
                if node.call is not get_tenant_db:
                    assert get_db not in [sub.call for sub in _dependency_nodes(node)], path
            assert get_auth_db in calls, path
            # Inspect endpoint-level parameters by callable sub-tree rather than parameter name
            # so routes cannot silently omit authz or swap db before authoritative checks.
            authz_positions = [
                i
                for i, node in enumerate(direct_dependencies)
                if node.call is not get_tenant_db
                and any(
                    sub.call in (get_tenant_context, get_authoritative_tenant_context)
                    for sub in _dependency_nodes(node)
                )
            ]
            db_position = next(
                i for i, node in enumerate(direct_dependencies) if node.call is get_tenant_db
            )
            assert authz_positions, f"{path} missing explicit TenantContext dependency"
            for position in authz_positions:
                assert position < db_position, path


def _derived_urls(base_url: str, suffix: str) -> tuple[str, str, str, str]:
    parsed = make_url(base_url)
    db_name = f"{parsed.database or 'icpe_test'}_{suffix}_test"
    admin = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
    async_url = parsed.set(database=db_name).render_as_string(hide_password=False)
    return db_name, admin, async_url, derive_sync_database_url(async_url)


@asynccontextmanager
async def _isolated_runtime_env(base_url: str) -> AsyncIterator[tuple[str, str, str, str]]:
    """Provision an isolated 0004 database and ephemeral least-privilege login roles."""
    suffix = uuid.uuid4().hex[:8]
    db_name, admin_url, migration_url, migration_sync = _derived_urls(base_url, f"auth05_{suffix}")
    runtime_role = f"icpe_runtime_{suffix}"
    auth_role = f"icpe_auth_{suffix}"
    runtime_pw = f"Runtime_{uuid.uuid4().hex}!"
    auth_pw = f"Auth_{uuid.uuid4().hex}!"

    def setup() -> None:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(f"CREATE DATABASE {db_name}")
        old_url, old_sync = os.environ.get("DATABASE_URL"), os.environ.get("DATABASE_URL_SYNC")
        try:
            os.environ["DATABASE_URL"] = migration_url
            os.environ["DATABASE_URL_SYNC"] = migration_sync
            get_settings.cache_clear()
            cfg = Config(str(BACKEND_DIR / "alembic.ini"))
            cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
            command.upgrade(cfg, "head")
        finally:
            if old_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = old_url
            if old_sync is None:
                os.environ.pop("DATABASE_URL_SYNC", None)
            else:
                os.environ["DATABASE_URL_SYNC"] = old_sync
            get_settings.cache_clear()
        raw_migration = migration_sync.replace("postgresql+psycopg://", "postgresql://", 1)
        with psycopg.connect(raw_migration) as conn:
            conn.execute(
                f"CREATE ROLE {runtime_role} LOGIN PASSWORD '{runtime_pw}' "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS INHERIT"
            )
            conn.execute(
                f"CREATE ROLE {auth_role} LOGIN PASSWORD '{auth_pw}' "
                "NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS INHERIT"
            )
            conn.execute(f"GRANT CONNECT ON DATABASE {db_name} TO {runtime_role}, {auth_role}")
            conn.execute(f"GRANT icpe_app_runtime TO {runtime_role} WITH INHERIT TRUE, SET FALSE")
            conn.execute(f"GRANT icpe_auth_lookup TO {auth_role} WITH INHERIT TRUE, SET FALSE")
            conn.execute(
                "INSERT INTO tenants (id,name,status) VALUES "
                "('tenant-a','Tenant A','active'),('tenant-b','Tenant B','active')"
            )
            conn.execute(
                "INSERT INTO users (id,email,display_name,status,is_platform_admin,"
                "must_change_password,token_version,failed_login_attempts) VALUES "
                "('user-a','a@example.test','A','active',false,false,1,0),"
                "('user-b','b@example.test','B','active',false,false,1,0)"
            )
            conn.execute(
                "INSERT INTO tenant_memberships "
                "(id,user_id,tenant_id,role,status,is_default) VALUES "
                "('member-a','user-a','tenant-a','owner','active',true),"
                "('member-b','user-b','tenant-b','owner','active',true)"
            )
            conn.commit()

    def teardown() -> None:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {db_name} WITH (FORCE)")
            conn.execute(f"DROP ROLE IF EXISTS {runtime_role}")
            conn.execute(f"DROP ROLE IF EXISTS {auth_role}")

    try:
        await asyncio.to_thread(setup)
        runtime_url = (
            make_url(migration_url)
            .set(username=runtime_role, password=runtime_pw)
            .render_as_string(hide_password=False)
        )
        auth_url = (
            make_url(migration_url)
            .set(username=auth_role, password=auth_pw)
            .render_as_string(hide_password=False)
        )
        yield db_name, runtime_url, auth_url, migration_url
    finally:
        await asyncio.to_thread(teardown)


@pytest.mark.asyncio
async def test_runtime_auth05_pg17_routes_roles_pool_reuse_and_worker_lifecycle(
    test_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _isolated_runtime_env(test_db_url) as (
        _db_name,
        runtime_url,
        auth_url,
        migration_url,
    ):
        private_key = Ed25519PrivateKey.generate()
        private_pem = private_key.private_bytes(
            Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()
        ).decode()
        public_pem = (
            private_key.public_key()
            .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
            .decode()
        )
        kid = "auth05-k1"
        monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
        monkeypatch.setenv("ICPE_AUTHZ_CACHE_TTL_SECONDS", "0")
        monkeypatch.setenv("ICPE_JWT_ACTIVE_KID", kid)
        monkeypatch.setenv("ICPE_JWT_PRIVATE_KEY_PEM", private_pem)
        monkeypatch.setenv("ICPE_JWT_VERIFICATION_KEYS", json.dumps({kid: public_pem}))
        monkeypatch.setenv("DATABASE_URL", runtime_url)
        monkeypatch.setenv("ICPE_AUTH_DATABASE_URL", auth_url)
        get_settings.cache_clear()

        runtime_engine = create_async_engine(runtime_url, pool_size=1, max_overflow=0)
        auth_engine = create_async_engine(auth_url, pool_size=1, max_overflow=0)
        runtime_factory = async_sessionmaker(
            runtime_engine, expire_on_commit=False, autoflush=False
        )
        auth_factory = async_sessionmaker(auth_engine, expire_on_commit=False, autoflush=False)
        db_session_module._engine = runtime_engine
        db_session_module._session_factory = runtime_factory
        db_session_module._auth_engine = auth_engine
        db_session_module._auth_session_factory = auth_factory
        app = create_app()
        app.state.jwt_keyring = Ed25519KeyRing.from_settings(get_settings())
        tokens = {
            tenant: app.state.jwt_keyring.issue_access_token(
                user_id=user, tenant_id=tenant, role="owner", token_version=1
            )[0]
            for tenant, user in (("tenant-a", "user-a"), ("tenant-b", "user-b"))
        }
        transport = ASGITransport(app=app)
        try:
            async with AsyncClient(transport=transport, base_url="http://testserver") as client:
                headers_a = {"Authorization": f"Bearer {tokens['tenant-a']}"}
                headers_b = {"Authorization": f"Bearer {tokens['tenant-b']}"}
                created_a = await client.post(
                    "/api/v1/sites",
                    headers=headers_a,
                    json={"name": "A site", "domain": "a.example"},
                )
                created_b = await client.post(
                    "/api/v1/sites",
                    headers=headers_b,
                    json={"name": "B site", "domain": "b.example"},
                )
                assert created_a.status_code == 201, created_a.text
                assert created_b.status_code == 201, created_b.text
                site_a, site_b = created_a.json(), created_b.json()
                a_list = await client.get("/api/v1/sites", headers=headers_a)
                assert [site["site_id"] for site in a_list.json()] == [site_a["site_id"]]
                assert (
                    await client.get(f"/api/v1/sites/{site_b['site_id']}", headers=headers_a)
                ).status_code == 404
                spoof_headers = {**headers_a, "X-Tenant-Id": "tenant-b"}
                spoof_list = await client.get("/api/v1/sites", headers=spoof_headers)
                assert [site["tenant_id"] for site in spoof_list.json()] == ["tenant-a"]
                spoof_create = await client.post(
                    "/api/v1/sites",
                    headers=spoof_headers,
                    json={"name": "Spoofed", "domain": "spoof.example"},
                )
                assert spoof_create.status_code == 201
                assert spoof_create.json()["tenant_id"] == "tenant-a"

                # This handler commits, then performs follow-up SELECTs with a new transaction.
                multi_tx = await client.post(
                    f"/api/v1/sites/{site_a['site_id']}/clusters",
                    headers=headers_a,
                    json={"name": "Tenant A cluster", "primary_topic": "RLS"},
                )
                assert multi_tx.status_code == 201, multi_tx.text
                assert any(c["name"] == "Tenant A cluster" for c in multi_tx.json()["clusters"])

                # Unseeded ai_capabilities fails clearly under icpe_app_runtime (SELECT-only grant),
                # and owner-seeded ai_capabilities allows GET /api/v1/ai/providers post-commit RLS.
                async with runtime_factory() as unseeded_runtime:
                    with pytest.raises(RuntimeError, match="seed ai_capabilities"):
                        await CapabilityRegistry().ensure_seeded(unseeded_runtime)
                    await unseeded_runtime.rollback()

                owner_engine = create_async_engine(migration_url, pool_size=1, max_overflow=0)
                owner_factory = async_sessionmaker(
                    owner_engine, expire_on_commit=False, autoflush=False
                )
                try:
                    async with owner_factory() as owner_session:
                        await CapabilityRegistry().ensure_seeded(owner_session)
                        await owner_session.commit()
                finally:
                    await owner_engine.dispose()

                providers_a = await client.get("/api/v1/ai/providers", headers=headers_a)
                providers_b = await client.get("/api/v1/ai/providers", headers=headers_b)
                assert providers_a.status_code == 200, providers_a.text
                assert providers_b.status_code == 200, providers_b.text
                assert providers_a.json()
                assert all(p["tenant_id"] == "tenant-a" for p in providers_a.json())
                assert all(p["tenant_id"] == "tenant-b" for p in providers_b.json())

                # Deliberately request backend PID via the pooled runtime connection.
                async with runtime_factory() as session:
                    pid_a = (await session.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                    await session.rollback()
                b_list = await client.get("/api/v1/sites", headers=headers_b)
                assert [site["tenant_id"] for site in b_list.json()] == ["tenant-b"]
                async with runtime_factory() as session:
                    pid_b = (await session.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                    await session.rollback()
                assert pid_a == pid_b

                # Raw checkout must have no tenant GUC and fail closed for all DML.
                async with runtime_factory() as raw:
                    pid_raw = (await raw.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                    current = (
                        await raw.execute(
                            text("SELECT current_setting('app.current_tenant_id', true)")
                        )
                    ).scalar_one()
                    assert pid_raw == pid_a
                    assert current in (None, "")
                    assert (await raw.execute(text("SELECT id FROM sites"))).scalars().all() == []
                    assert (
                        await raw.execute(text("UPDATE sites SET name='blocked'"))
                    ).rowcount == 0
                    assert (await raw.execute(text("DELETE FROM sites"))).rowcount == 0
                    with pytest.raises(DBAPIError) as denied_insert:
                        await raw.execute(
                            text(
                                "INSERT INTO sites "
                                "(id,tenant_id,name,domain,base_url,cms_type,language,status) "
                                "VALUES ('noctx','tenant-a','x','x.test','https://x.test',"
                                "'wordpress','fa','active')"
                            )
                        )
                    assert getattr(denied_insert.value.orig, "sqlstate", None) == "42501"
                    await raw.rollback()

            # Privilege boundaries and SET ROLE denial use the login principals directly.
            async with runtime_factory() as runtime:
                for table in (
                    "users",
                    "refresh_tokens",
                    "tenant_invitations",
                    "tenant_memberships",
                    "auth_security_events",
                ):
                    with pytest.raises(DBAPIError) as denied:
                        await runtime.execute(text(f"SELECT id FROM {table}"))
                    assert getattr(denied.value.orig, "sqlstate", None) == "42501"
                    await runtime.rollback()
                with pytest.raises(DBAPIError) as denied_role:
                    await runtime.execute(text("SET ROLE icpe_app_runtime"))
                assert getattr(denied_role.value.orig, "sqlstate", None) == "42501"
                await runtime.rollback()
            async with auth_factory() as auth:
                for table in ("sites", "keywords", "ai_providers"):
                    with pytest.raises(DBAPIError) as denied:
                        await auth.execute(text(f"SELECT id FROM {table}"))
                    assert getattr(denied.value.orig, "sqlstate", None) == "42501"
                    await auth.rollback()

            # Worker API applies transaction-local tenant context after every commit.
            async with open_tenant_session("tenant-a", session_factory=runtime_factory) as worker:
                worker_pid = (await worker.execute(text("SELECT pg_backend_pid()"))).scalar_one()
                assert (
                    await worker.execute(text("SELECT tenant_id FROM sites"))
                ).scalars().all() == ["tenant-a", "tenant-a"]
            async with open_tenant_session("tenant-b", session_factory=runtime_factory) as worker:
                assert (
                    await worker.execute(text("SELECT tenant_id FROM sites"))
                ).scalars().all() == ["tenant-b"]
                await worker.execute(
                    text("UPDATE sites SET name='Worker B' WHERE tenant_id='tenant-b'")
                )
                await worker.commit()
                assert (
                    await worker.execute(text("SELECT tenant_id FROM sites"))
                ).scalars().all() == ["tenant-b"]
                cross_update = await worker.execute(
                    text("UPDATE sites SET name='Worker A' WHERE tenant_id='tenant-a'")
                )
                assert cross_update.rowcount == 0
                await worker.commit()
                assert (
                    await worker.execute(text("SELECT tenant_id FROM sites"))
                ).scalars().all() == ["tenant-b"]
            for should_raise in (False, True):
                try:
                    async with open_tenant_session(
                        "tenant-a", session_factory=runtime_factory
                    ) as worker:
                        before = (
                            await worker.execute(text("SELECT count(*) FROM sites"))
                        ).scalar_one()
                        await worker.execute(
                            text("UPDATE sites SET name='uncommitted' WHERE tenant_id='tenant-a'")
                        )
                        if should_raise:
                            raise RuntimeError("expected worker failure")
                        assert before == 2
                except RuntimeError as exc:
                    assert should_raise and str(exc) == "expected worker failure"
                async with runtime_factory() as clean:
                    assert (
                        await clean.execute(text("SELECT pg_backend_pid()"))
                    ).scalar_one() == worker_pid
                    assert (
                        await clean.execute(
                            text("SELECT current_setting('app.current_tenant_id', true)")
                        )
                    ).scalar_one() in (None, "")
                    assert (await clean.execute(text("SELECT id FROM sites"))).scalars().all() == []
                    await clean.rollback()
                async with open_tenant_session(
                    "tenant-a", session_factory=runtime_factory
                ) as verify_rollback:
                    assert (
                        await verify_rollback.execute(
                            text("SELECT count(*) FROM sites WHERE name='uncommitted'")
                        )
                    ).scalar_one() == 0
        finally:
            await db_session_module.dispose_engine()
            get_settings.cache_clear()


@pytest.mark.asyncio
@pytest.mark.parametrize("tenant_id", ["", "   ", "\t"])
async def test_get_tenant_db_rejects_empty_context_before_session_use(tenant_id: str) -> None:
    class NoUseSession:
        info: dict[str, object] = {}
        sync_session = object()

    session = NoUseSession()
    with pytest.raises(HTTPException) as exc_info:
        async for _ in get_tenant_db(TenantContext(tenant_id, "actor"), session):  # type: ignore[arg-type]
            pytest.fail("invalid tenant context yielded a session")
    assert exc_info.value.status_code == 403
    assert session.info == {}


@pytest.mark.asyncio
@pytest.mark.parametrize("tenant_id", ["", "   ", "\t"])
async def test_open_tenant_session_rejects_empty_tenant_without_factory_use(
    tenant_id: str,
) -> None:
    def forbidden_factory() -> Any:
        pytest.fail("session factory must not be accessed for invalid tenant")

    with pytest.raises(ValueError, match="tenant_id"):
        async with open_tenant_session(tenant_id, session_factory=forbidden_factory):  # type: ignore[arg-type]
            pytest.fail("invalid tenant session was entered")

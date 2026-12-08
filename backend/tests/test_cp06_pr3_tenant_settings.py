"""CP06-PR3 tests: TenantSettingsService and GET/PATCH /api/v1/tenants/settings."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from icpe.config import get_settings
from icpe.db.models import Site, TenantSettings
from icpe.db.session import get_auth_db, get_db
from icpe.main import create_app
from icpe.security.authz_cache import AuthzCache, get_authz_cache
from icpe.security.tokens import Ed25519KeyRing, generate_ed25519_pem_pair
from test_auth_context import _InMemoryRedisKV, _seed_identity


@asynccontextmanager
async def _settings_app_context(
    db_engine: AsyncEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> AsyncIterator[tuple[AsyncClient, Ed25519KeyRing]]:
    priv_pem, pub_pem = generate_ed25519_pem_pair()
    monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
    monkeypatch.setenv("ICPE_JWT_ACTIVE_KID", "k-pr3")
    monkeypatch.setenv("ICPE_JWT_PRIVATE_KEY_PEM", priv_pem)
    monkeypatch.setenv("ICPE_JWT_VERIFICATION_KEYS", json.dumps({"k-pr3": pub_pem}))
    monkeypatch.setenv("ICPE_AUTHZ_CACHE_TTL_SECONDS", "30")
    get_settings.cache_clear()

    settings = get_settings()
    keyring = Ed25519KeyRing.from_settings(settings)
    cache = AuthzCache(
        redis_url=settings.redis_url,
        ttl_seconds=30,
        redis_client=_InMemoryRedisKV(),  # type: ignore[arg-type]
    )

    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_auth_db] = _override_db
    app.dependency_overrides[get_authz_cache] = lambda: cache

    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver") as c:
            yield c, keyring
    finally:
        app.dependency_overrides.clear()
        get_settings.cache_clear()


def _auth_header(
    keyring: Ed25519KeyRing,
    *,
    user_id: str,
    tenant_id: str,
    role: str,
) -> dict[str, str]:
    token, _ = keyring.issue_access_token(
        user_id=user_id,
        tenant_id=tenant_id,
        role=role,
        token_version=1,
    )
    return {"Authorization": f"Bearer {token}"}


async def _seed_tenant_roles_and_sites(db_session: AsyncSession) -> None:
    for role in ("owner", "admin", "editor", "viewer"):
        await _seed_identity(
            db_session,
            user_id=f"usr_{role}_pr3_a",
            tenant_id="ten_pr3_a",
            role=role,
        )
    await _seed_identity(
        db_session,
        user_id="usr_owner_pr3_b",
        tenant_id="ten_pr3_b",
        role="owner",
    )
    db_session.add_all(
        [
            Site(
                id="site_pr3_a",
                tenant_id="ten_pr3_a",
                name="Site A",
                domain="a.pr3.example.test",
                base_url="https://a.pr3.example.test",
                cms_type="wordpress",
                language="fa",
            ),
            Site(
                id="site_pr3_b",
                tenant_id="ten_pr3_b",
                name="Site B",
                domain="b.pr3.example.test",
                base_url="https://b.pr3.example.test",
                cms_type="wordpress",
                language="fa",
            ),
        ]
    )
    await db_session.commit()


@pytest.mark.asyncio
async def test_get_settings_returns_virtual_defaults_without_db_write(
    db_engine: AsyncEngine,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_tenant_roles_and_sites(db_session)
    monkeypatch.setenv("MEDIA_TENANT_QUOTA_BYTES", "2048000")
    monkeypatch.setenv("MEDIA_TENANT_QUOTA_COUNT", "125")

    async with _settings_app_context(db_engine, monkeypatch) as (client, keyring):
        resp = await client.get(
            "/api/v1/tenants/settings",
            headers=_auth_header(
                keyring,
                user_id="usr_viewer_pr3_a",
                tenant_id="ten_pr3_a",
                role="viewer",
            ),
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body == {
            "tenant_id": "ten_pr3_a",
            "workspace_display_name": None,
            "default_locale": "fa-IR",
            "default_tone": "professional",
            "default_site_id": None,
            "media_quota_bytes": 2048000,
            "media_quota_count": 125,
            "updated_at": None,
        }

    row_count = (
        await db_session.execute(select(func.count()).select_from(TenantSettings))
    ).scalar_one()
    assert row_count == 0


@pytest.mark.asyncio
async def test_patch_settings_creates_updates_and_clears_fields(
    db_engine: AsyncEngine,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_tenant_roles_and_sites(db_session)

    async with _settings_app_context(db_engine, monkeypatch) as (client, keyring):
        headers = _auth_header(
            keyring,
            user_id="usr_admin_pr3_a",
            tenant_id="ten_pr3_a",
            role="admin",
        )

        # First PATCH creates the row and leaves omitted fields at defaults
        r1 = await client.patch(
            "/api/v1/tenants/settings",
            headers=headers,
            json={
                "workspace_display_name": "  استودیو محتوا  ",
                "default_locale": "en-US",
                "default_site_id": "site_pr3_a",
            },
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["tenant_id"] == "ten_pr3_a"
        assert d1["workspace_display_name"] == "استودیو محتوا"
        assert d1["default_locale"] == "en-US"
        assert d1["default_tone"] == "professional"
        assert d1["default_site_id"] == "site_pr3_a"
        assert d1["updated_at"] is not None

        # Second PATCH updates only default_tone
        r2 = await client.patch(
            "/api/v1/tenants/settings",
            headers=headers,
            json={"default_tone": "casual"},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["workspace_display_name"] == "استودیو محتوا"
        assert d2["default_locale"] == "en-US"
        assert d2["default_tone"] == "casual"
        assert d2["default_site_id"] == "site_pr3_a"

        # Explicit null clears nullable fields while preserving non-null fields
        r3 = await client.patch(
            "/api/v1/tenants/settings",
            headers=headers,
            json={"workspace_display_name": None, "default_site_id": None},
        )
        assert r3.status_code == 200
        d3 = r3.json()
        assert d3["workspace_display_name"] is None
        assert d3["default_site_id"] is None
        assert d3["default_locale"] == "en-US"
        assert d3["default_tone"] == "casual"

        # Explicit null on non-nullable fields is rejected with 422
        r_bad_locale = await client.patch(
            "/api/v1/tenants/settings",
            headers=headers,
            json={"default_locale": None},
        )
        assert r_bad_locale.status_code == 422

        r_bad_tone = await client.patch(
            "/api/v1/tenants/settings",
            headers=headers,
            json={"default_tone": None},
        )
        assert r_bad_tone.status_code == 422


@pytest.mark.asyncio
async def test_patch_settings_concurrent_first_calls_create_single_row(
    db_engine: AsyncEngine,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_tenant_roles_and_sites(db_session)

    async with _settings_app_context(db_engine, monkeypatch) as (client, keyring):
        headers = _auth_header(
            keyring,
            user_id="usr_owner_pr3_a",
            tenant_id="ten_pr3_a",
            role="owner",
        )

        responses = await asyncio.gather(
            *[
                client.patch(
                    "/api/v1/tenants/settings",
                    headers=headers,
                    json={"workspace_display_name": f"Workspace {i}"},
                )
                for i in range(6)
            ]
        )
        assert all(resp.status_code == 200 for resp in responses)

    row_count = (
        await db_session.execute(
            select(func.count())
            .select_from(TenantSettings)
            .where(TenantSettings.tenant_id == "ten_pr3_a")
        )
    ).scalar_one()
    assert row_count == 1


@pytest.mark.asyncio
async def test_settings_rbac_allows_all_roles_get_and_admin_only_patch(
    db_engine: AsyncEngine,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_tenant_roles_and_sites(db_session)

    async with _settings_app_context(db_engine, monkeypatch) as (client, keyring):
        for role in ("owner", "admin", "editor", "viewer"):
            get_resp = await client.get(
                "/api/v1/tenants/settings",
                headers=_auth_header(
                    keyring,
                    user_id=f"usr_{role}_pr3_a",
                    tenant_id="ten_pr3_a",
                    role=role,
                ),
            )
            assert get_resp.status_code == 200

        for role in ("editor", "viewer"):
            patch_resp = await client.patch(
                "/api/v1/tenants/settings",
                headers=_auth_header(
                    keyring,
                    user_id=f"usr_{role}_pr3_a",
                    tenant_id="ten_pr3_a",
                    role=role,
                ),
                json={"default_tone": "formal"},
            )
            assert patch_resp.status_code == 403

        for role in ("owner", "admin"):
            patch_resp = await client.patch(
                "/api/v1/tenants/settings",
                headers=_auth_header(
                    keyring,
                    user_id=f"usr_{role}_pr3_a",
                    tenant_id="ten_pr3_a",
                    role=role,
                ),
                json={"default_tone": f"tone-{role}"},
            )
            assert patch_resp.status_code == 200


@pytest.mark.asyncio
async def test_patch_settings_rejects_missing_or_cross_tenant_site_id(
    db_engine: AsyncEngine,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_tenant_roles_and_sites(db_session)

    async with _settings_app_context(db_engine, monkeypatch) as (client, keyring):
        headers = _auth_header(
            keyring,
            user_id="usr_owner_pr3_a",
            tenant_id="ten_pr3_a",
            role="owner",
        )

        missing_resp = await client.patch(
            "/api/v1/tenants/settings",
            headers=headers,
            json={"default_site_id": "site_nonexistent"},
        )
        assert missing_resp.status_code == 404

        cross_tenant_resp = await client.patch(
            "/api/v1/tenants/settings",
            headers=headers,
            json={"default_site_id": "site_pr3_b"},
        )
        assert cross_tenant_resp.status_code == 404


@pytest.mark.asyncio
async def test_deleting_referenced_site_nulls_default_site_id_preserves_row(
    db_engine: AsyncEngine,
    db_session: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await _seed_tenant_roles_and_sites(db_session)

    async with _settings_app_context(db_engine, monkeypatch) as (client, keyring):
        headers = _auth_header(
            keyring,
            user_id="usr_owner_pr3_a",
            tenant_id="ten_pr3_a",
            role="owner",
        )

        patch_resp = await client.patch(
            "/api/v1/tenants/settings",
            headers=headers,
            json={
                "workspace_display_name": "Preserved Workspace",
                "default_locale": "en-US",
                "default_site_id": "site_pr3_a",
            },
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["default_site_id"] == "site_pr3_a"

        await db_session.execute(text("DELETE FROM sites WHERE id = 'site_pr3_a'"))
        await db_session.commit()

        get_resp = await client.get("/api/v1/tenants/settings", headers=headers)
        assert get_resp.status_code == 200
        data = get_resp.json()
        assert data["tenant_id"] == "ten_pr3_a"
        assert data["workspace_display_name"] == "Preserved Workspace"
        assert data["default_locale"] == "en-US"
        assert data["default_site_id"] is None

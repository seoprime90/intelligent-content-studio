"""AUTH-04 RBAC validation and tenant governance regression coverage (PostgreSQL fixtures)."""

from __future__ import annotations

import asyncio
import json
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from httpx import ASGITransport, AsyncClient
from pydantic import SecretStr, ValidationError
from sqlalchemy import select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_auth_rate_limiter
from icpe.config import derive_sync_database_url, get_settings
from icpe.db.auth_models import (
    AuthSecurityEvent,
    RefreshToken,
    TenantInvitation,
    TenantMembership,
    User,
)
from icpe.db.models import Site, Tenant
from icpe.db.session import dispose_engine
from icpe.main import create_app
from icpe.repositories.auth import AuthRepository
from icpe.schemas.tenants import TenantMemberProvisionRequest
from icpe.security.auth import require_roles
from icpe.security.csrf import CSRF_COOKIE_NAME, CSRF_HEADER_NAME, REFRESH_COOKIE_NAME
from icpe.security.rate_limit import AuthRateLimiter
from icpe.security.tokens import Ed25519KeyRing, generate_ed25519_pem_pair, sha256_hex
from test_auth_api import _BrokenRedis, _HealthyInMemoryRedis, _multi_session_pg_app
from test_auth_context import _bearer_app_context, _InMemoryRedisKV, _seed_identity
from test_db_isolation_and_prod_config import _isolated_0004_auth_login_env


def test_require_roles_rejects_empty_or_invalid_role_at_construction() -> None:
    with pytest.raises(ValueError):
        require_roles()
    with pytest.raises(ValueError):
        require_roles("superuser")
    with pytest.raises(ValueError):
        require_roles("owner", "")


@pytest.mark.parametrize("password", ["short", "x" * 129])
def test_member_provision_validation_never_discloses_password(password: str) -> None:
    with pytest.raises(ValidationError) as caught:
        TenantMemberProvisionRequest(
            email="new@example.test",
            display_name="New User",
            role="viewer",
            initial_password=SecretStr(password),
        )
    assert password not in str(caught.value)
    assert password not in repr(caught.value.errors())


async def _seed_governance_tenant(db: AsyncSession) -> dict[str, str]:
    ids = {role: f"usr_{role}_auth04" for role in ("owner", "admin", "editor", "viewer")}
    for role, user_id in ids.items():
        await _seed_identity(db, user_id=user_id, tenant_id="ten_auth04", role=role)
    db.add(
        Site(
            id="site_auth04",
            tenant_id="ten_auth04",
            name="AUTH04",
            domain="auth04.example.test",
            base_url="https://auth04.example.test",
            cms_type="wordpress",
            language="en",
        )
    )
    await db.commit()
    return ids


def _bearer(
    keyring: Ed25519KeyRing,
    user_id: str,
    role: str,
    tenant: str = "ten_auth04",
    token_version: int = 1,
) -> str:
    raw, _ = keyring.issue_access_token(
        user_id=user_id, tenant_id=tenant, role=role, token_version=token_version
    )
    return f"Bearer {raw}"


def _install_healthy_rate_limiter(client: AsyncClient) -> AuthRateLimiter:
    transport = client._transport  # type: ignore[attr-defined]
    limiter = AuthRateLimiter(
        redis_url="redis://localhost:6380/0",
        redis_client=_HealthyInMemoryRedis(),
        enable_lru_fallback=False,
    )
    transport.app.dependency_overrides[get_auth_rate_limiter] = lambda: limiter
    return limiter


@pytest.mark.asyncio
async def test_role_matrix_covers_domain_reads_and_tenant_management(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """All role classes are checked across each domain router and governance boundary."""
    users = await _seed_governance_tenant(db_session)
    now = datetime.now(UTC)
    for role, user_id in users.items():
        db_session.add(
            RefreshToken(
                id=f"rt_matrix_{role}",
                user_id=user_id,
                tenant_id="ten_auth04",
                family_id=f"fam_matrix_{role}",
                token_hash=sha256_hex(f"raw-matrix-{role}"),
                family_created_at=now,
                expires_at=now + timedelta(hours=1),
            )
        )
    await db_session.commit()
    async with _bearer_app_context(db_session, monkeypatch) as (client, keyring, _cache):
        _install_healthy_rate_limiter(client)
        reads = [
            ("GET", "/api/v1/sites"),
            ("GET", "/api/v1/sites/site_auth04"),
            ("GET", "/api/v1/sites/site_auth04/sync/history"),
            ("GET", "/api/v1/sites/site_auth04/inventory"),
            ("GET", "/api/v1/sites/site_auth04/keywords"),
            ("GET", "/api/v1/sites/site_auth04/keywords/missing/metrics"),
            ("GET", "/api/v1/sites/site_auth04/mappings"),
            ("GET", "/api/v1/sites/site_auth04/intent"),
            ("GET", "/api/v1/sites/site_auth04/clusters"),
            ("GET", "/api/v1/sites/site_auth04/intelligence/dashboard"),
            ("GET", "/api/v1/sites/site_auth04/intelligence/results"),
            ("GET", "/api/v1/sites/site_auth04/intelligence/recommendations"),
            ("GET", "/api/v1/sites/site_auth04/intelligence/events"),
            ("GET", "/api/v1/ai/capabilities"),
            ("GET", "/api/v1/ai/providers"),
            ("GET", "/api/v1/ai/models"),
            ("GET", "/api/v1/ai/task-profiles"),
            ("GET", "/api/v1/ai/usage"),
            ("GET", "/api/v1/ai/logs"),
            ("GET", "/api/v1/ai/evaluations"),
            ("GET", "/api/v1/ai/audit-logs"),
            ("GET", "/api/v1/tenants/members"),
            ("GET", "/api/v1/tenants/invitations"),
        ]
        for role, user_id in users.items():
            headers = {"Authorization": _bearer(keyring, user_id, role)}
            for method, path in reads:
                response = await client.request(method, path, headers=headers)
                should_be_admin = path.startswith("/api/v1/tenants/") or path in {
                    "/api/v1/ai/providers",
                    "/api/v1/ai/usage",
                    "/api/v1/ai/logs",
                    "/api/v1/ai/task-profiles",
                    "/api/v1/ai/audit-logs",
                }
                if should_be_admin and role in ("editor", "viewer"):
                    assert response.status_code == 403, (role, method, path, response.text)
                else:
                    assert response.status_code not in (401, 403), (
                        role,
                        method,
                        path,
                        response.text,
                    )
        for method, path in reads:
            response = await client.request(method, path)
            assert response.status_code == 401, (method, path, response.text)
        protected_auth_calls = (
            ("GET", "/api/v1/auth/me", None),
            ("GET", "/api/v1/auth/invitations", None),
            ("POST", "/api/v1/auth/logout-all", None),
            ("POST", "/api/v1/auth/switch-tenant", {"tenant_id": "ten_auth04"}),
            (
                "POST",
                "/api/v1/auth/password/change",
                {"current_password": "Old-Password-123!", "new_password": "New-Password-123!"},
            ),
            (
                "POST",
                "/api/v1/tenants/members",
                {
                    "email": "unauth@example.test",
                    "display_name": "No",
                    "role": "viewer",
                    "initial_password": "LongEnoughPassword!23",
                },
            ),
            (
                "POST",
                "/api/v1/tenants/invitations",
                {"email": "unauth-invite@example.test", "role": "viewer"},
            ),
            (
                "POST",
                "/api/v1/tenants/invitations/missing/accept",
                None,
            ),
        )
        for method, path, body in protected_auth_calls:
            kwargs: dict[str, object] = {}
            if path.endswith("switch-tenant"):
                client.cookies.set(CSRF_COOKIE_NAME, "csrf-unauth")
                kwargs["headers"] = {
                    "Origin": "http://testserver",
                    CSRF_HEADER_NAME: "csrf-unauth",
                }
            elif path.endswith("password/change"):
                kwargs["headers"] = {"Origin": "http://testserver"}
            if body is not None:
                kwargs["json"] = body
            response = await client.request(method, path, **kwargs)
            assert response.status_code == 401, (method, path, response.text)
        client.cookies.clear()
        for role, user_id in users.items():
            member_token = {"Authorization": _bearer(keyring, user_id, role)}
            for path, method, body in (
                ("/api/v1/auth/me", "GET", None),
                ("/api/v1/auth/invitations", "GET", None),
                ("/api/v1/auth/switch-tenant", "POST", {"tenant_id": "ten_auth04"}),
                (
                    "/api/v1/auth/password/change",
                    "POST",
                    {
                        "current_password": "Wrong-Old-Password-123!",
                        "new_password": "New-Valid-Password-123!",
                    },
                ),
            ):
                extra: dict[str, object] = {"headers": member_token}
                if body is not None:
                    extra["json"] = body
                if path.endswith("switch-tenant"):
                    csrf_val = f"csrf-matrix-{role}"
                    client.cookies.set(CSRF_COOKIE_NAME, csrf_val)
                    client.cookies.set(REFRESH_COOKIE_NAME, f"raw-matrix-{role}")
                    extra["headers"] = {
                        **member_token,
                        "Origin": "http://testserver",
                        CSRF_HEADER_NAME: csrf_val,
                    }
                elif path.endswith("password/change"):
                    extra["headers"] = {
                        **member_token,
                        "Origin": "http://testserver",
                    }
                authenticated = await client.request(method, path, **extra)
                if path.endswith("password/change"):
                    assert authenticated.status_code == 401
                else:
                    assert authenticated.status_code not in (401, 403), (
                        role,
                        path,
                        authenticated.text,
                    )
            client.cookies.clear()
            logged_out = await client.post("/api/v1/auth/logout-all", headers=member_token)
            assert logged_out.status_code == 204
        assert (await client.get("/api/v1/health")).status_code == 200


@pytest.mark.asyncio
async def test_site_and_seo_mutation_role_boundaries(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    users = await _seed_governance_tenant(db_session)
    async with _bearer_app_context(db_session, monkeypatch) as (client, keyring, _cache):
        site_create = {
            "name": "New site",
            "domain": "new-site.example.test",
            "base_url": "https://new-site.example.test",
        }
        for role in ("viewer", "editor"):
            headers = {"Authorization": _bearer(keyring, users[role], role)}
            response = await client.post("/api/v1/sites", json=site_create, headers=headers)
            assert response.status_code == 403
        for role in ("owner", "admin"):
            headers = {"Authorization": _bearer(keyring, users[role], role)}
            response = await client.post(
                "/api/v1/sites",
                json={**site_create, "domain": f"{role}.example.test"},
                headers=headers,
            )
            assert response.status_code == 201
        admin_headers = {"Authorization": _bearer(keyring, users["admin"], "admin")}
        provider = await client.post(
            "/api/v1/ai/providers",
            headers=admin_headers,
            json={"vendor": "openai", "name": "AUTH04 admin provider"},
        )
        assert provider.status_code == 201, provider.text
        for role in ("viewer", "editor"):
            headers = {"Authorization": _bearer(keyring, users[role], role)}
            r = await client.put(
                "/api/v1/sites/site_auth04/integrations/rankmath",
                json={"use_rest_meta": True},
                headers=headers,
            )
            assert r.status_code == 403
        # Viewer is read-only; editors can use the SEO mutation surface.
        for role, expected in (("viewer", 403), ("editor", 201)):
            headers = {"Authorization": _bearer(keyring, users[role], role)}
            response = await client.post(
                "/api/v1/sites/site_auth04/keywords",
                json={"keyword": "RBAC keyword", "source_name": "manual"},
                headers=headers,
            )
            assert response.status_code == expected


@pytest.mark.asyncio
async def test_admin_cannot_escalate_or_manage_owner_and_cross_tenant_records_are_hidden(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    users = await _seed_governance_tenant(db_session)
    await _seed_identity(
        db_session, user_id="usr_b_owner_auth04", tenant_id="ten_b_auth04", role="owner"
    )
    await _seed_identity(
        db_session, user_id="usr_b_member_auth04", tenant_id="ten_b_auth04", role="editor"
    )
    db_session.add(
        TenantInvitation(
            id="inv_b_auth04",
            tenant_id="ten_b_auth04",
            user_id=None,
            email="b-invite@example.test",
            role="owner",
            token_hash="a" * 64,
            expires_at=datetime.now(UTC) + timedelta(days=1),
            invited_by="usr_b_owner_auth04",
        )
    )
    await db_session.commit()
    async with _bearer_app_context(db_session, monkeypatch) as (client, keyring, _cache):
        _install_healthy_rate_limiter(client)
        admin = {"Authorization": _bearer(keyring, users["admin"], "admin")}
        member_body = {
            "email": "new-owner@example.test",
            "display_name": "New",
            "role": "owner",
            "initial_password": "LongEnoughPassword!23",
        }
        assert (
            await client.post("/api/v1/tenants/members", json=member_body, headers=admin)
        ).status_code == 403
        owner_headers = {"Authorization": _bearer(keyring, users["owner"], "owner")}
        owner_invite = await client.post(
            "/api/v1/tenants/invitations",
            json={"email": "owner-invite@example.test", "role": "owner"},
            headers=owner_headers,
        )
        assert owner_invite.status_code == 201
        owner_invite_id = owner_invite.json()["invitation"]["id"]
        for response in (
            await client.patch(
                f"/api/v1/tenants/members/{users['owner']}", json={"role": "viewer"}, headers=admin
            ),
            await client.patch(
                f"/api/v1/tenants/members/{users['owner']}",
                json={"status": "suspended"},
                headers=admin,
            ),
            await client.patch(
                f"/api/v1/tenants/members/{users['owner']}",
                json={"status": "active"},
                headers=admin,
            ),
            await client.patch(
                f"/api/v1/tenants/members/{users['editor']}",
                json={"role": "owner"},
                headers=admin,
            ),
            await client.delete(f"/api/v1/tenants/members/{users['owner']}", headers=admin),
            await client.post(
                "/api/v1/tenants/invitations",
                json={"email": "another-owner@example.test", "role": "owner"},
                headers=admin,
            ),
            await client.delete(f"/api/v1/tenants/invitations/{owner_invite_id}", headers=admin),
            await client.post(
                f"/api/v1/tenants/invitations/{owner_invite_id}/resend", headers=admin
            ),
        ):
            assert response.status_code == 403, response.text
        admin_member = await client.post(
            "/api/v1/tenants/members",
            json={
                "email": "admin-created@example.test",
                "display_name": "Admin Created",
                "role": "viewer",
                "initial_password": "LongEnoughPassword!23",
            },
            headers=admin,
        )
        assert admin_member.status_code == 201
        admin_invite = await client.post(
            "/api/v1/tenants/invitations",
            json={"email": "admin-invite@example.test", "role": "editor"},
            headers=admin,
        )
        assert admin_invite.status_code == 201
        admin_invite_id = admin_invite.json()["invitation"]["id"]
        assert (
            await client.post(
                f"/api/v1/tenants/invitations/{admin_invite_id}/resend", headers=admin
            )
        ).status_code == 200
        assert (
            await client.delete(f"/api/v1/tenants/invitations/{admin_invite_id}", headers=admin)
        ).status_code == 204
        admin_b = {"Authorization": _bearer(keyring, users["admin"], "admin")}
        for headers in (owner_headers, admin_b):
            requests = (
                (
                    "PATCH",
                    "/api/v1/tenants/members/usr_b_member_auth04",
                    {"json": {"role": "viewer"}},
                ),
                ("DELETE", "/api/v1/tenants/members/usr_b_member_auth04", {}),
                ("DELETE", "/api/v1/tenants/invitations/inv_b_auth04", {}),
                ("POST", "/api/v1/tenants/invitations/inv_b_auth04/resend", {}),
            )
            for method, path, kwargs in requests:
                r = await client.request(method, path, headers=headers, **kwargs)
                assert r.status_code == 404
        for path in ("/api/v1/tenants/members", "/api/v1/tenants/invitations"):
            data = (await client.get(path, headers=owner_headers)).json()
            assert all(
                "ten_b_auth04" not in str(item) and "usr_b_" not in str(item) for item in data
            )


@pytest.mark.asyncio
async def test_invitation_create_resend_revoke_and_accept_lifecycle(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    users = await _seed_governance_tenant(db_session)
    async with _bearer_app_context(db_session, monkeypatch) as (client, keyring, _cache):
        _install_healthy_rate_limiter(client)
        owner = {"Authorization": _bearer(keyring, users["owner"], "owner")}
        created = await client.post(
            "/api/v1/tenants/invitations",
            json={"email": "new-invite@example.test", "role": "editor"},
            headers=owner,
        )
        assert created.status_code == 201
        payload = created.json()
        token = payload["one_time_invite_token"]
        invitation_id = payload["invitation"]["id"]
        assert token
        listed = await client.get("/api/v1/tenants/invitations", headers=owner)
        assert token not in listed.text and "token_hash" not in listed.text
        before = (
            await db_session.execute(
                select(TenantInvitation).where(TenantInvitation.id == invitation_id)
            )
        ).scalar_one()
        old_hash, old_expiry = before.token_hash, before.expires_at
        resent = await client.post(
            f"/api/v1/tenants/invitations/{invitation_id}/resend", headers=owner
        )
        assert resent.status_code == 200
        new_token = resent.json()["one_time_invite_token"]
        assert new_token and new_token != token
        await db_session.refresh(before)
        assert before.token_hash != old_hash and before.expires_at > old_expiry
        accept_old = await client.post(
            "/api/v1/auth/invitations/accept",
            headers={"Origin": "http://testserver"},
            json={
                "token": token,
                "display_name": "Invitee",
                "password": "LongEnoughPassword!23",
            },
        )
        assert accept_old.status_code == 404
        accept_new = await client.post(
            "/api/v1/auth/invitations/accept",
            headers={"Origin": "http://testserver"},
            json={
                "token": new_token,
                "display_name": "Invitee",
                "password": "LongEnoughPassword!23",
            },
        )
        assert accept_new.status_code in (200, 201)
        assert token not in caplog.text and new_token not in caplog.text
        revoked = await client.post(
            "/api/v1/tenants/invitations",
            json={"email": "revoke@example.test", "role": "viewer"},
            headers=owner,
        )
        revoke_id = revoked.json()["invitation"]["id"]
        assert (
            await client.delete(f"/api/v1/tenants/invitations/{revoke_id}", headers=owner)
        ).status_code == 204
        assert (
            await db_session.execute(
                select(TenantInvitation).where(TenantInvitation.id == revoke_id)
            )
        ).scalar_one_or_none() is None
        events = (await db_session.execute(select(AuthSecurityEvent))).scalars().all()
        revoked_event = next(e for e in events if e.event_type == "tenant.invitation.revoked")
        assert revoked_event.email_hash
        assert revoked_event.details_json["role"] == "viewer"
        assert "email" not in revoked_event.details_json
        assert token not in str([event.details_json for event in events])


@pytest.mark.asyncio
async def test_provisioned_user_login_and_password_change_and_existing_email_conflict(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    users = await _seed_governance_tenant(db_session)
    await _seed_identity(
        db_session, user_id="usr_same_tenant_auth04", tenant_id="ten_auth04", role="viewer"
    )
    await _seed_identity(
        db_session, user_id="usr_other_tenant_auth04", tenant_id="ten_other_auth04", role="viewer"
    )
    async with _bearer_app_context(db_session, monkeypatch) as (client, keyring, _cache):
        _install_healthy_rate_limiter(client)
        owner = {"Authorization": _bearer(keyring, users["owner"], "owner")}
        secret = "Provisioned-Secure-Password-123!"
        response = await client.post(
            "/api/v1/tenants/members",
            headers=owner,
            json={
                "email": "provisioned@example.test",
                "display_name": "Provisioned",
                "role": "editor",
                "initial_password": secret,
            },
        )
        assert response.status_code == 201, response.text
        member = response.json()
        user = (
            await db_session.execute(select(User).where(User.id == member["user_id"]))
        ).scalar_one()
        membership = (
            await db_session.execute(
                select(TenantMembership).where(
                    TenantMembership.user_id == user.id, TenantMembership.tenant_id == "ten_auth04"
                )
            )
        ).scalar_one()
        assert user.must_change_password is True and membership.status == "active"
        assert (
            await client.post(
                "/api/v1/auth/login",
                headers={"Origin": "http://testserver"},
                json={
                    "email": user.email,
                    "password": secret,
                },
            )
        ).status_code == 200
        login = (
            await client.post(
                "/api/v1/auth/login",
                headers={"Origin": "http://testserver"},
                json={"email": user.email, "password": secret},
            )
        ).json()
        changed = await client.post(
            "/api/v1/auth/password/change",
            headers={
                "Authorization": f"Bearer {login['access_token']}",
                "Origin": "http://testserver",
            },
            json={"current_password": secret, "new_password": "Changed-Secure-Password-456!"},
        )
        assert changed.status_code == 204
        for email in ("usr_same_tenant_auth04@example.com", "usr_other_tenant_auth04@example.com"):
            conflict = await client.post(
                "/api/v1/tenants/members",
                headers=owner,
                json={
                    "email": email,
                    "display_name": "Existing",
                    "role": "viewer",
                    "initial_password": secret,
                },
            )
            assert conflict.status_code == 409
        for bad_password in ("short", "x" * 129):
            rejected = await client.post(
                "/api/v1/tenants/members",
                headers=owner,
                json={
                    "email": "invalid-password@example.test",
                    "display_name": "Invalid",
                    "role": "viewer",
                    "initial_password": bad_password,
                },
            )
            assert rejected.status_code == 422 and bad_password not in rejected.text
            assert bad_password not in caplog.text
            audit_rows = (await db_session.execute(select(AuthSecurityEvent))).scalars().all()
            assert all(bad_password not in json.dumps(ev.details_json) for ev in audit_rows)
            assert all(secret not in json.dumps(ev.details_json) for ev in audit_rows)


@pytest.mark.asyncio
async def test_last_owner_protection_and_self_modification_rules(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    users = await _seed_governance_tenant(db_session)
    db_session.add_all(
        [
            User(
                id="usr_invited_owner_auth04",
                email="invited-owner@example.test",
                display_name="Invited",
                status="active",
                token_version=1,
            ),
            User(
                id="usr_suspended_owner_auth04",
                email="suspended-owner@example.test",
                display_name="Suspended",
                status="active",
                token_version=1,
            ),
        ]
    )
    await db_session.flush()
    db_session.add_all(
        [
            TenantMembership(
                id="mem_invited_owner_auth04",
                user_id="usr_invited_owner_auth04",
                tenant_id="ten_auth04",
                role="owner",
                status="invited",
                is_default=False,
            ),
            TenantMembership(
                id="mem_suspended_owner_auth04",
                user_id="usr_suspended_owner_auth04",
                tenant_id="ten_auth04",
                role="owner",
                status="suspended",
                is_default=False,
            ),
        ]
    )
    await db_session.commit()
    async with _bearer_app_context(db_session, monkeypatch) as (client, keyring, _cache):
        _install_healthy_rate_limiter(client)
        owner = {"Authorization": _bearer(keyring, users["owner"], "owner")}
        assert (
            await client.patch(
                f"/api/v1/tenants/members/{users['viewer']}",
                json={"role": None},
                headers=owner,
            )
        ).status_code == 422
        for body in ({"role": "viewer"}, {"status": "suspended"}):
            response = await client.patch(
                f"/api/v1/tenants/members/{users['owner']}", json=body, headers=owner
            )
            assert response.status_code == 409
        assert (
            await client.delete(f"/api/v1/tenants/members/{users['owner']}", headers=owner)
        ).status_code == 409
        # A second active owner makes self-demotion/removal legal; the invariant remains satisfied.
        admin_membership = (
            await db_session.execute(
                select(TenantMembership).where(
                    TenantMembership.user_id == users["admin"],
                    TenantMembership.tenant_id == "ten_auth04",
                )
            )
        ).scalar_one()
        admin_membership.role = "owner"
        await db_session.commit()
        promoted_token = {"Authorization": _bearer(keyring, users["admin"], "owner")}
        changed = await client.patch(
            f"/api/v1/tenants/members/{users['owner']}",
            json={"status": "suspended"},
            headers=promoted_token,
        )
        assert changed.status_code == 200
        result = await db_session.execute(
            select(TenantMembership).where(
                TenantMembership.tenant_id == "ten_auth04",
                TenantMembership.role == "owner",
                TenantMembership.status == "active",
            )
        )
        assert len(result.scalars().all()) >= 1


@pytest.mark.asyncio
async def test_invitation_rate_limit_returns_429(
    test_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    priv, pub = generate_ed25519_pem_pair()
    monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
    monkeypatch.setenv("ICPE_JWT_ACTIVE_KID", "auth04-rate")
    monkeypatch.setenv("ICPE_JWT_PRIVATE_KEY_PEM", priv)
    monkeypatch.setenv("ICPE_JWT_VERIFICATION_KEYS", json.dumps({"auth04-rate": pub}))
    get_settings.cache_clear()
    async with _multi_session_pg_app(test_db_url) as (_engine, factory, _hasher, _old, app):
        async with factory() as db:
            db.add(Tenant(id="ten_429_auth04", name="Rate limit", status="active"))
            db.add(
                User(
                    id="usr_429_auth04",
                    email="429@example.test",
                    display_name="Owner",
                    status="active",
                    token_version=1,
                )
            )
            await db.flush()
            db.add(
                TenantMembership(
                    id="mem_429_auth04",
                    user_id="usr_429_auth04",
                    tenant_id="ten_429_auth04",
                    role="owner",
                    status="active",
                    is_default=True,
                )
            )
            await db.commit()
        limiter = AuthRateLimiter(
            redis_url="redis://localhost:6380/0",
            redis_client=_HealthyInMemoryRedis(),
            invite_token_limit=1,
        )
        app.dependency_overrides[get_auth_rate_limiter] = lambda: limiter
        keyring = Ed25519KeyRing.from_settings(get_settings())
        headers = {"Authorization": _bearer(keyring, "usr_429_auth04", "owner", "ten_429_auth04")}
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            first = await client.post(
                "/api/v1/tenants/invitations",
                headers=headers,
                json={"email": "first@example.test", "role": "viewer"},
            )
            second = await client.post(
                "/api/v1/tenants/invitations",
                headers=headers,
                json={"email": "second@example.test", "role": "viewer"},
            )
        assert first.status_code == 201
        assert second.status_code == 429
        assert second.headers.get("Retry-After")
        app.dependency_overrides.pop(get_auth_rate_limiter, None)
        await limiter.aclose()


@pytest.mark.asyncio
async def test_every_editor_domain_mutation_rejects_viewers_and_admin_only_routes_reject_editors(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    users = await _seed_governance_tenant(db_session)
    async with _bearer_app_context(db_session, monkeypatch) as (client, keyring, _cache):
        mutation_cases: list[tuple[str, str, dict[str, object] | None, bool]] = [
            (
                "POST",
                "/api/v1/sites",
                {"name": "blocked", "domain": "blocked-matrix.example.test"},
                True,
            ),
            ("PATCH", "/api/v1/sites/site_auth04", {"name": "blocked"}, True),
            ("PUT", "/api/v1/sites/site_auth04/integrations/wordpress", {"username": "wp"}, True),
            (
                "PUT",
                "/api/v1/sites/site_auth04/integrations/rankmath",
                {"use_rest_meta": True},
                True,
            ),
            (
                "PUT",
                "/api/v1/sites/site_auth04/integrations/gsc",
                {"property_uri": "https://example.test/"},
                True,
            ),
            ("POST", "/api/v1/sites/site_auth04/sync", {"job_type": "full_sync"}, False),
            ("POST", "/api/v1/sites/site_auth04/keywords", {"keyword": "matrix keyword"}, False),
            (
                "PATCH",
                "/api/v1/sites/site_auth04/keywords/missing/status",
                {"status": "ignored"},
                False,
            ),
            (
                "POST",
                "/api/v1/sites/site_auth04/mappings",
                {"page_id": "missing", "keyword_id": "missing"},
                False,
            ),
            (
                "PATCH",
                "/api/v1/sites/site_auth04/mappings/missing/review",
                {"review_status": "approved"},
                False,
            ),
            ("POST", "/api/v1/sites/site_auth04/intent/classify", None, False),
            ("POST", "/api/v1/sites/site_auth04/intent/approve", {"ids": ["missing"]}, False),
            (
                "POST",
                "/api/v1/sites/site_auth04/intent/missing/override",
                {"intent": "informational", "note": "review"},
                False,
            ),
            ("POST", "/api/v1/sites/site_auth04/intent/missing/reset", None, False),
            ("POST", "/api/v1/sites/site_auth04/clusters/auto", None, False),
            ("POST", "/api/v1/sites/site_auth04/clusters", {"name": "matrix cluster"}, False),
            ("PATCH", "/api/v1/sites/site_auth04/clusters/missing", {"name": "edited"}, False),
            (
                "PATCH",
                "/api/v1/sites/site_auth04/clusters/missing/status",
                {"status": "approved"},
                False,
            ),
            (
                "POST",
                "/api/v1/sites/site_auth04/clusters/move",
                {"keyword_id": "missing", "to_cluster_id": "missing"},
                False,
            ),
            (
                "POST",
                "/api/v1/sites/site_auth04/clusters/merge",
                {"cluster_ids": ["a", "b"], "name": "merged"},
                False,
            ),
            (
                "POST",
                "/api/v1/sites/site_auth04/clusters/missing/split",
                {"keyword_ids": ["missing"], "name": "split"},
                False,
            ),
            ("POST", "/api/v1/sites/site_auth04/clusters/undo", None, False),
            ("POST", "/api/v1/sites/site_auth04/intelligence/analyze", None, False),
            (
                "POST",
                "/api/v1/sites/site_auth04/intelligence/recommendations/missing/decide",
                {"decision": "approved"},
                False,
            ),
            (
                "POST",
                "/api/v1/ai/evaluations",
                {
                    "task_key": "seo",
                    "dataset_name": "test",
                    "provider_name": "test",
                    "model_key": "test",
                    "sample_count": 1,
                },
                False,
            ),
            ("POST", "/api/v1/ai/providers", {"vendor": "openai", "name": "provider"}, True),
            ("PATCH", "/api/v1/ai/providers/missing", {"name": "provider"}, True),
            ("POST", "/api/v1/ai/providers/missing/test", None, True),
            ("POST", "/api/v1/ai/models/missing/test", None, True),
            (
                "POST",
                "/api/v1/ai/models",
                {
                    "provider_id": "missing",
                    "model_key": "model",
                    "display_name": "Model",
                    "capabilities": ["seo"],
                },
                True,
            ),
            ("PATCH", "/api/v1/ai/task-profiles/missing", {"routing_preference": "balanced"}, True),
            (
                "POST",
                "/api/v1/ai/task-profiles/missing/routing-rules",
                {"provider_id": "missing"},
                True,
            ),
            (
                "POST",
                "/api/v1/ai/task-profiles/missing/fallback-rules",
                {"fallback_provider_id": "missing"},
                True,
            ),
        ]
        for method, path, body, _admin_only in mutation_cases:
            kwargs: dict[str, object] = {}
            if body is not None:
                kwargs["json"] = body
            response = await client.request(method, path, **kwargs)
            assert response.status_code == 401, (method, path, response.text)
        for role in ("viewer", "editor"):
            headers = {"Authorization": _bearer(keyring, users[role], role)}
            for method, path, body, admin_only in mutation_cases:
                kwargs: dict[str, object] = {"headers": headers}
                if body is not None:
                    kwargs["json"] = body
                response = await client.request(method, path, **kwargs)
                if role == "viewer" or (role == "editor" and admin_only):
                    assert response.status_code == 403, (role, method, path, response.text)
                else:
                    assert response.status_code not in (401, 403), (
                        role,
                        method,
                        path,
                        response.text,
                    )


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["demote", "suspend", "remove"])
async def test_owner_self_change_with_second_owner_revokes_tokens_and_audits(
    action: str, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    users = await _seed_governance_tenant(db_session)
    admin_membership = (
        await db_session.execute(
            select(TenantMembership).where(
                TenantMembership.user_id == users["admin"],
                TenantMembership.tenant_id == "ten_auth04",
            )
        )
    ).scalar_one()
    admin_membership.role = "owner"
    await db_session.flush()
    expiry = datetime.now(UTC) + timedelta(days=1)
    raw_refresh = "raw-refresh-self-auth04"
    db_session.add(
        RefreshToken(
            id="rt_self_auth04",
            user_id=users["admin"],
            tenant_id="ten_auth04",
            family_id="family_self_auth04",
            token_hash=sha256_hex(raw_refresh),
            family_created_at=datetime.now(UTC),
            expires_at=expiry,
        )
    )
    await db_session.commit()
    async with _bearer_app_context(db_session, monkeypatch) as (client, keyring, _cache):
        limiter = _install_healthy_rate_limiter(client)
        old_token = _bearer(keyring, users["admin"], "owner")
        if action == "demote":
            result = await client.patch(
                f"/api/v1/tenants/members/{users['admin']}",
                headers={"Authorization": old_token},
                json={"role": "editor"},
            )
        elif action == "suspend":
            result = await client.patch(
                f"/api/v1/tenants/members/{users['admin']}",
                headers={"Authorization": old_token},
                json={"status": "suspended"},
            )
        else:
            result = await client.delete(
                f"/api/v1/tenants/members/{users['admin']}", headers={"Authorization": old_token}
            )
        assert result.status_code in (200, 204)
        token_row = (
            await db_session.execute(
                select(RefreshToken).where(RefreshToken.id == "rt_self_auth04")
            )
        ).scalar_one_or_none()
        if action == "remove":
            # PostgreSQL's composite membership FK cascades token-row deletion on removal.
            assert token_row is None or token_row.revoke_reason == "membership_revoked"
        else:
            assert token_row is not None
            assert token_row.revoke_reason == "membership_revoked"
        changed_user = (
            await db_session.execute(select(User).where(User.id == users["admin"]))
        ).scalar_one()
        assert changed_user.token_version == 2
        assert f"authz:{users['admin']}:*" in limiter._client.deleted_patterns  # type: ignore[union-attr]
        old_sensitive = await client.post(
            "/api/v1/sites",
            headers={"Authorization": old_token},
            json={"name": "blocked", "domain": "blocked-self.example.test"},
        )
        assert old_sensitive.status_code == 401
        refresh = await client.post(
            "/api/v1/auth/refresh",
            headers={"Origin": "http://testserver", CSRF_HEADER_NAME: "csrf-self"},
            cookies={REFRESH_COOKIE_NAME: raw_refresh, CSRF_COOKIE_NAME: "csrf-self"},
        )
        assert refresh.status_code == 401
        events = (
            (
                await db_session.execute(
                    select(AuthSecurityEvent).where(AuthSecurityEvent.user_id == users["admin"])
                )
            )
            .scalars()
            .all()
        )
        assert any(
            event.event_type
            in {"tenant.member.updated", "tenant.member.suspended", "tenant.member.removed"}
            for event in events
        )
        if action == "suspend":
            await db_session.refresh(changed_user)
            assert changed_user.token_version == 3
            reactivated = await client.patch(
                f"/api/v1/tenants/members/{users['admin']}",
                headers={"Authorization": _bearer(keyring, users["owner"], "owner")},
                json={"status": "active"},
            )
            assert reactivated.status_code == 200
            fresh = _bearer(
                keyring, users["admin"], "owner", token_version=changed_user.token_version
            )
            assert (
                await client.get("/api/v1/sites", headers={"Authorization": fresh})
            ).status_code == 200


@pytest.mark.asyncio
async def test_removing_default_membership_promotes_earliest_remaining_active_membership(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    users = await _seed_governance_tenant(db_session)
    await _seed_identity(
        db_session, user_id="usr_default_auth04", tenant_id="ten_auth04", role="viewer"
    )
    db_session.add(Tenant(id="ten_default_secondary", name="Secondary", status="active"))
    await db_session.flush()
    earlier = datetime.now(UTC) - timedelta(days=2)
    db_session.add(
        TenantMembership(
            id="mem_default_secondary",
            user_id="usr_default_auth04",
            tenant_id="ten_default_secondary",
            role="editor",
            status="active",
            is_default=False,
            created_at=earlier,
            updated_at=earlier,
        )
    )
    await db_session.commit()
    async with _bearer_app_context(db_session, monkeypatch) as (client, keyring, _cache):
        _install_healthy_rate_limiter(client)
        removed = await client.delete(
            "/api/v1/tenants/members/usr_default_auth04",
            headers={"Authorization": _bearer(keyring, users["owner"], "owner")},
        )
        assert removed.status_code == 204
    promoted = (
        await db_session.execute(
            select(TenantMembership).where(
                TenantMembership.user_id == "usr_default_auth04",
                TenantMembership.tenant_id == "ten_default_secondary",
            )
        )
    ).scalar_one()
    assert promoted.is_default is True


@pytest.mark.asyncio
async def test_existing_user_cross_tenant_invite_accept_and_switch(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    users = await _seed_governance_tenant(db_session)
    await _seed_identity(
        db_session,
        user_id="usr_tenant_b_owner_auth04",
        tenant_id="ten_b_accept_auth04",
        role="owner",
    )
    await _seed_identity(
        db_session, user_id="usr_other_auth04", tenant_id="ten_auth04", role="viewer"
    )
    await _seed_identity(
        db_session,
        user_id="usr_tenant_c_owner_auth04",
        tenant_id="ten_c_expired_auth04",
        role="owner",
    )
    expired = TenantInvitation(
        id="inv_expired_auth04",
        tenant_id="ten_c_expired_auth04",
        user_id=users["viewer"],
        email="usr_viewer_auth04@example.com",
        role="editor",
        token_hash=None,
        expires_at=datetime.now(UTC) - timedelta(hours=1),
        invited_by="usr_tenant_c_owner_auth04",
    )
    db_session.add(expired)
    db_session.add(
        RefreshToken(
            id="rt_viewer_switch_auth04",
            user_id=users["viewer"],
            tenant_id="ten_auth04",
            family_id="fam_viewer_switch_auth04",
            token_hash=sha256_hex("raw-viewer-switch-auth04"),
            family_created_at=datetime.now(UTC),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )
    await db_session.commit()
    async with _bearer_app_context(db_session, monkeypatch) as (client, keyring, _cache):
        _install_healthy_rate_limiter(client)
        owner_b = {
            "Authorization": _bearer(
                keyring, "usr_tenant_b_owner_auth04", "owner", "ten_b_accept_auth04"
            )
        }
        create = await client.post(
            "/api/v1/tenants/invitations",
            headers=owner_b,
            json={"email": "usr_viewer_auth04@example.com", "role": "editor"},
        )
        assert create.status_code == 201
        invitation_id = create.json()["invitation"]["id"]
        assert create.json()["one_time_invite_token"] is None
        another_user_invite = await client.post(
            "/api/v1/tenants/invitations",
            headers=owner_b,
            json={"email": "usr_editor_auth04@example.com", "role": "viewer"},
        )
        assert another_user_invite.status_code == 201
        viewer_auth = {"Authorization": _bearer(keyring, users["viewer"], "viewer")}
        pending = await client.get("/api/v1/auth/invitations", headers=viewer_auth)
        assert pending.status_code == 200
        pending_ids = {row["id"] for row in pending.json()}
        assert invitation_id in pending_ids and "inv_expired_auth04" not in pending_ids
        assert another_user_invite.json()["invitation"]["id"] not in pending_ids
        other_user = {"Authorization": _bearer(keyring, users["editor"], "editor")}
        wrong_user = await client.post(
            f"/api/v1/tenants/invitations/{invitation_id}/accept", headers=other_user
        )
        assert wrong_user.status_code == 403
        new_user_invite = await client.post(
            "/api/v1/tenants/invitations",
            headers=owner_b,
            json={"email": "brand-new-auth04@example.test", "role": "viewer"},
        )
        new_user_wrong_accept = await client.post(
            f"/api/v1/tenants/invitations/{new_user_invite.json()['invitation']['id']}/accept",
            headers=viewer_auth,
        )
        assert new_user_wrong_accept.status_code == 403
        expired_accept = await client.post(
            "/api/v1/tenants/invitations/inv_expired_auth04/accept", headers=viewer_auth
        )
        assert expired_accept.status_code == 404
        bad_jwt_accept = await client.post(
            f"/api/v1/tenants/invitations/{invitation_id}/accept",
            headers={"Authorization": "Bearer invalid.jwt.token"},
        )
        assert bad_jwt_accept.status_code == 401
        accepted = await client.post(
            f"/api/v1/tenants/invitations/{invitation_id}/accept", headers=viewer_auth
        )
        assert accepted.status_code == 200
        replay = await client.post(
            f"/api/v1/tenants/invitations/{invitation_id}/accept", headers=viewer_auth
        )
        assert replay.status_code == 409
        client.cookies.set(CSRF_COOKIE_NAME, "csrf-switch-b")
        client.cookies.set(REFRESH_COOKIE_NAME, "raw-viewer-switch-auth04")
        switched = await client.post(
            "/api/v1/auth/switch-tenant",
            headers={
                **viewer_auth,
                "Origin": "http://testserver",
                CSRF_HEADER_NAME: "csrf-switch-b",
            },
            json={"tenant_id": "ten_b_accept_auth04"},
        )
        client.cookies.clear()
        assert switched.status_code == 200, switched.text
        switched_me = await client.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {switched.json()['access_token']}"},
        )
        assert switched_me.status_code == 200
        assert switched_me.json()["active_tenant"]["id"] == "ten_b_accept_auth04"
        assert (
            await client.get(
                "/api/v1/auth/me", headers={"Authorization": "Bearer invalid.jwt.token"}
            )
        ).status_code == 401
        # Inviting an existing user: deleting the invited membership must 409 without orphaning.
        revoke_existing = await client.post(
            "/api/v1/tenants/invitations",
            headers=owner_b,
            json={"email": "usr_other_auth04@example.com", "role": "viewer"},
        )
        revoke_id = revoke_existing.json()["invitation"]["id"]
        assert (
            await client.delete("/api/v1/tenants/members/usr_other_auth04", headers=owner_b)
        ).status_code == 409
        other_user_row = (
            await db_session.execute(select(User).where(User.id == "usr_other_auth04"))
        ).scalar_one()
        assert other_user_row.token_version == 1
        assert (
            await client.delete(f"/api/v1/tenants/invitations/{revoke_id}", headers=owner_b)
        ).status_code == 204
        assert (
            await db_session.execute(
                select(TenantMembership).where(
                    TenantMembership.user_id == "usr_other_auth04",
                    TenantMembership.tenant_id == "ten_b_accept_auth04",
                )
            )
        ).scalar_one_or_none() is None
        reinvited = await client.post(
            "/api/v1/tenants/invitations",
            headers=owner_b,
            json={"email": "usr_other_auth04@example.com", "role": "viewer"},
        )
        assert reinvited.status_code == 201


@pytest.mark.asyncio
async def test_sensitive_routes_bypass_stale_authorization_cache(
    db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    users = await _seed_governance_tenant(db_session)
    redis_kv = _InMemoryRedisKV()
    async with _bearer_app_context(
        db_session, monkeypatch, cache_client=redis_kv, cache_ttl=30
    ) as (client, keyring, _cache):
        viewer_token = _bearer(keyring, users["viewer"], "viewer").removeprefix("Bearer ")
        # Deliberately stale privileged cache state must not grant an authoritative route.
        redis_kv.store[f"authz:{users['viewer']}:ten_auth04"] = (
            json.dumps(
                {
                    "user_status": "active",
                    "token_version": 1,
                    "tenant_status": "active",
                    "membership_status": "active",
                    "role": "owner",
                    "is_locked": False,
                }
            ),
            30,
        )
        original = AuthRepository.get_user_by_id
        lookups = 0

        async def counted(self: AuthRepository, user_id: str) -> User | None:
            nonlocal lookups
            lookups += 1
            return await original(self, user_id)

        monkeypatch.setattr(AuthRepository, "get_user_by_id", counted)
        auth = {"Authorization": f"Bearer {viewer_token}"}
        responses = [
            await client.post(
                "/api/v1/sites",
                headers=auth,
                json={"name": "blocked", "domain": "blocked.example.test"},
            ),
            await client.put(
                "/api/v1/sites/site_auth04/integrations/rankmath",
                headers=auth,
                json={"use_rest_meta": True},
            ),
            await client.put(
                "/api/v1/sites/site_auth04/integrations/wordpress",
                headers=auth,
                json={"username": "wordpress"},
            ),
            await client.put(
                "/api/v1/sites/site_auth04/integrations/gsc",
                headers=auth,
                json={"property_uri": "https://auth04.example.test/"},
            ),
            await client.get("/api/v1/ai/providers", headers=auth),
            await client.get("/api/v1/tenants/members", headers=auth),
        ]
        assert [response.status_code for response in responses] == [403, 403, 403, 403, 403, 403]
        assert lookups >= 6
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_tenant_mutations_fail_closed_on_redis_outage_and_return_429(
    test_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    priv, pub = generate_ed25519_pem_pair()
    monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
    monkeypatch.setenv("ICPE_JWT_ACTIVE_KID", "auth04")
    monkeypatch.setenv("ICPE_JWT_PRIVATE_KEY_PEM", priv)
    monkeypatch.setenv("ICPE_JWT_VERIFICATION_KEYS", json.dumps({"auth04": pub}))
    get_settings.cache_clear()
    async with _multi_session_pg_app(test_db_url, redis_client=_BrokenRedis()) as (
        _engine,
        factory,
        _hasher,
        _limiter,
        app,
    ):
        async with factory() as db:
            db.add(Tenant(id="ten_rate_auth04", name="Rate", status="active"))
            db.add(
                User(
                    id="usr_rate_auth04",
                    email="rate@example.test",
                    display_name="Rate",
                    status="active",
                    token_version=1,
                )
            )
            await db.flush()
            db.add(
                TenantMembership(
                    id="mem_rate_auth04",
                    user_id="usr_rate_auth04",
                    tenant_id="ten_rate_auth04",
                    role="owner",
                    status="active",
                    is_default=True,
                )
            )
            db.add(
                TenantInvitation(
                    id="inv_rate_auth04",
                    tenant_id="ten_rate_auth04",
                    user_id=None,
                    email="resend@example.test",
                    role="viewer",
                    token_hash="b" * 64,
                    expires_at=datetime.now(UTC) + timedelta(hours=24),
                    invited_by="usr_rate_auth04",
                )
            )
            await db.commit()
        settings = get_settings()
        keyring = Ed25519KeyRing.from_settings(settings)
        token = _bearer(keyring, "usr_rate_auth04", "owner", "ten_rate_auth04")
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            headers = {"Authorization": token}
            for response in (
                await client.post(
                    "/api/v1/tenants/invitations",
                    headers=headers,
                    json={"email": "outage@example.test", "role": "viewer"},
                ),
                await client.post(
                    "/api/v1/tenants/invitations/inv_rate_auth04/resend", headers=headers
                ),
            ):
                assert response.status_code == 503
                assert response.headers.get("Retry-After") == "1"
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_two_owner_self_removals_serialize_on_real_postgresql(
    test_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Independent HTTP sessions contend on the tenant row; one owner remains without deadlock."""
    priv, pub = generate_ed25519_pem_pair()
    monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
    monkeypatch.setenv("ICPE_JWT_ACTIVE_KID", "auth04-concurrent")
    monkeypatch.setenv("ICPE_JWT_PRIVATE_KEY_PEM", priv)
    monkeypatch.setenv("ICPE_JWT_VERIFICATION_KEYS", json.dumps({"auth04-concurrent": pub}))
    get_settings.cache_clear()
    async with _multi_session_pg_app(test_db_url) as (_engine, factory, _hasher, _limiter, app):
        async with factory() as db:
            db.add(Tenant(id="ten_owners_auth04", name="Owners", status="active"))
            for uid in ("usr_owner_a_auth04", "usr_owner_b_auth04"):
                db.add(
                    User(
                        id=uid,
                        email=f"{uid}@example.test",
                        display_name=uid,
                        status="active",
                        token_version=1,
                    )
                )
            await db.flush()
            for uid in ("usr_owner_a_auth04", "usr_owner_b_auth04"):
                db.add(
                    TenantMembership(
                        id=f"mem_{uid}",
                        user_id=uid,
                        tenant_id="ten_owners_auth04",
                        role="owner",
                        status="active",
                        is_default=(uid == "usr_owner_a_auth04"),
                    )
                )
            await db.commit()
        keyring = Ed25519KeyRing.from_settings(get_settings())
        auth_a = {
            "Authorization": _bearer(keyring, "usr_owner_a_auth04", "owner", "ten_owners_auth04")
        }
        auth_b = {
            "Authorization": _bearer(keyring, "usr_owner_b_auth04", "owner", "ten_owners_auth04")
        }
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            results = await asyncio.gather(
                client.delete("/api/v1/tenants/members/usr_owner_a_auth04", headers=auth_a),
                client.delete("/api/v1/tenants/members/usr_owner_b_auth04", headers=auth_b),
            )
            assert sorted(r.status_code for r in results) == [204, 409]
            # Also serialize concurrent PATCH self-demote & self-suspend on fresh pair of owners.
            await client.post(
                "/api/v1/tenants/members",
                headers=auth_a if results[0].status_code == 409 else auth_b,
                json={
                    "email": "usr_owner_c_auth04@example.test",
                    "display_name": "Owner C",
                    "role": "owner",
                    "initial_password": "LongEnoughPassword!23",
                },
            )
        async with factory() as db:
            remaining_before = (
                (
                    await db.execute(
                        select(TenantMembership).where(
                            TenantMembership.tenant_id == "ten_owners_auth04",
                            TenantMembership.role == "owner",
                            TenantMembership.status == "active",
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(remaining_before) == 2
            ids = [m.user_id for m in remaining_before]
            # Provisioned Owner C starts with must_change_password=True; clear it so both
            # owners can exercise concurrent PATCH self-demote/self-suspend serialization.
            for uid in ids:
                user_row = (await db.execute(select(User).where(User.id == uid))).scalar_one()
                user_row.must_change_password = False
            await db.commit()
        auth_p1 = {"Authorization": _bearer(keyring, ids[0], "owner", "ten_owners_auth04")}
        auth_p2 = {"Authorization": _bearer(keyring, ids[1], "owner", "ten_owners_auth04")}
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            patch_results = await asyncio.gather(
                client.patch(
                    f"/api/v1/tenants/members/{ids[0]}",
                    headers=auth_p1,
                    json={"role": "editor"},
                ),
                client.patch(
                    f"/api/v1/tenants/members/{ids[1]}",
                    headers=auth_p2,
                    json={"status": "suspended"},
                ),
            )
        assert sorted(r.status_code for r in patch_results) == [200, 409]
        async with factory() as db:
            remaining = (
                (
                    await db.execute(
                        select(TenantMembership).where(
                            TenantMembership.tenant_id == "ten_owners_auth04",
                            TenantMembership.role == "owner",
                            TenantMembership.status == "active",
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert len(remaining) == 1
    get_settings.cache_clear()


@pytest.mark.asyncio
async def test_tenant_governance_uses_auth_login_pool_and_runtime_role_cannot_read_auth_tables(
    test_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    priv, pub = generate_ed25519_pem_pair()
    async with _isolated_0004_auth_login_env(test_db_url) as (_role, auth_url, _native_dsn):
        admin_url = (
            make_url(test_db_url)
            .set(database=make_url(auth_url).database)
            .render_as_string(hide_password=False)
        )
        monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
        monkeypatch.setenv("ICPE_JWT_ACTIVE_KID", "auth04-pg-role")
        monkeypatch.setenv("ICPE_JWT_PRIVATE_KEY_PEM", priv)
        monkeypatch.setenv("ICPE_JWT_VERIFICATION_KEYS", json.dumps({"auth04-pg-role": pub}))
        monkeypatch.setenv("ICPE_AUTH_DATABASE_URL", auth_url)
        # Keep app DATABASE_URL distinct to prove governance uses ICPE_AUTH_DATABASE_URL.
        monkeypatch.setenv("DATABASE_URL", admin_url)
        get_settings.cache_clear()
        await dispose_engine()
        app = create_app()
        app.dependency_overrides[get_auth_rate_limiter] = lambda: AuthRateLimiter(
            redis_url="redis://localhost:6380/0",
            redis_client=_HealthyInMemoryRedis(),  # type: ignore[arg-type]
            enable_lru_fallback=False,
        )
        keyring = Ed25519KeyRing.from_settings(get_settings())
        headers = {"Authorization": _bearer(keyring, "usr_alpha", "owner", "ten_alpha")}
        try:
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                result = await client.get("/api/v1/tenants/members", headers=headers)
                assert result.status_code == 200, result.text
                assert any(row["user_id"] == "usr_alpha" for row in result.json())

                created_invite = await client.post(
                    "/api/v1/tenants/invitations",
                    headers=headers,
                    json={"email": "pool-invite@example.test", "role": "editor"},
                )
                assert created_invite.status_code == 201, created_invite.text
                invite_id = created_invite.json()["invitation"]["id"]

                listed_invites = await client.get("/api/v1/tenants/invitations", headers=headers)
                assert listed_invites.status_code == 200
                assert any(row["id"] == invite_id for row in listed_invites.json())

                revoked_invite = await client.delete(
                    f"/api/v1/tenants/invitations/{invite_id}", headers=headers
                )
                assert revoked_invite.status_code == 204

            runtime_sync = derive_sync_database_url(admin_url).replace(
                "postgresql+psycopg://", "postgresql://", 1
            )
            with psycopg.connect(runtime_sync, autocommit=True) as conn:
                conn.execute("SET ROLE icpe_app_runtime")
                with pytest.raises(psycopg.errors.InsufficientPrivilege):
                    conn.execute("SELECT id FROM users LIMIT 1")
        finally:
            app.dependency_overrides.clear()
            await dispose_engine()
            get_settings.cache_clear()

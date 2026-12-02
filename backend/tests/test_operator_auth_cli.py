"""AUTH-06 operator CLI integration tests against an isolated 0004 PG17 database."""

from __future__ import annotations

import asyncio
import datetime
import io
import json
import os
import subprocess
import sys
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from icpe.config import derive_sync_database_url, get_settings
from icpe.db.auth_models import (
    AuthSecurityEvent,
    RefreshToken,
    TenantMembership,
    User,
)
from icpe.db.models import Tenant
from icpe.db.session import dispose_engine
from icpe.main import create_app
from icpe.repositories.auth import AuthRepository
from icpe.security.tokens import generate_ed25519_pem_pair, hash_email
from icpe.services.operator_auth_service import (
    BootstrapConflictError,
    BootstrapValidationError,
    OperatorAuthService,
)

BACKEND_DIR = Path(__file__).resolve().parents[1]
CLI = BACKEND_DIR / ".venv" / "bin" / "icpe"
INITIAL_PASSWORD = "Auth06-Initial-Secret-77!"
RESET_PASSWORD = "Auth06-Reset-Secret-77!"


@asynccontextmanager
async def _isolated_0004_auth_lookup_env(base_url: str) -> AsyncIterator[tuple[str, str, str]]:
    """Use a fresh 0004 DB and a non-owner login inheriting icpe_auth_lookup."""
    parsed = make_url(base_url)
    suffix = uuid.uuid4().hex[:8]
    db_name = f"{parsed.database or 'icpe_test'}_auth06_{suffix}_test"
    role = f"icpe_auth06_{suffix}"
    password = f"Auth06_{uuid.uuid4().hex}!"
    admin_url = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
    migration_url = parsed.set(database=db_name).render_as_string(hide_password=False)
    migration_sync = derive_sync_database_url(migration_url)

    def setup() -> None:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(f"CREATE DATABASE {db_name}")
        previous = {key: os.environ.get(key) for key in ("DATABASE_URL", "DATABASE_URL_SYNC")}
        try:
            os.environ["DATABASE_URL"] = migration_url
            os.environ["DATABASE_URL_SYNC"] = migration_sync
            get_settings.cache_clear()
            config = Config(str(BACKEND_DIR / "alembic.ini"))
            config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
            command.upgrade(config, "head")
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value
            get_settings.cache_clear()
        raw_url = migration_sync.replace("postgresql+psycopg://", "postgresql://", 1)
        with psycopg.connect(raw_url) as conn:
            conn.execute(
                f"CREATE ROLE {role} LOGIN PASSWORD '{password}' NOSUPERUSER "
                "NOCREATEDB NOCREATEROLE NOBYPASSRLS INHERIT"
            )
            conn.execute(f"GRANT CONNECT ON DATABASE {db_name} TO {role}")
            conn.execute(f"GRANT icpe_auth_lookup TO {role} WITH INHERIT TRUE, SET FALSE")
            conn.commit()

    def teardown() -> None:
        with psycopg.connect(admin_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {db_name} WITH (FORCE)")
            conn.execute(f"DROP ROLE IF EXISTS {role}")

    await asyncio.to_thread(setup)
    auth_url = parsed.set(database=db_name, username=role, password=password).render_as_string(
        hide_password=False
    )
    try:
        yield db_name, auth_url, migration_url
    finally:
        await dispose_engine()
        get_settings.cache_clear()
        await asyncio.to_thread(teardown)


@pytest.fixture
def auth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
    monkeypatch.setenv("ICPE_AUTHZ_CACHE_TTL_SECONDS", "0")


@asynccontextmanager
async def _auth_db(url: str) -> AsyncIterator[Any]:
    engine = create_async_engine(url, pool_size=4, max_overflow=4)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    try:
        yield factory
    finally:
        await engine.dispose()


async def _counts(migration_url: str) -> tuple[int, int, int]:
    engine = create_async_engine(migration_url)
    try:
        async with engine.connect() as connection:
            counts: list[int] = []
            for model in (Tenant, User, TenantMembership):
                counts.append(
                    int((await connection.scalar(select(func.count()).select_from(model))) or 0)
                )
            return counts[0], counts[1], counts[2]
    finally:
        await engine.dispose()


async def _bootstrap(
    url: str,
    *,
    ensure: bool = False,
    password: str = INITIAL_PASSWORD,
    email: str = "owner@example.test",
    tenant_id: str = "tenant-auth06",
) -> Any:
    engine = create_async_engine(url)
    try:
        async with OperatorAuthService(
            session_factory=async_sessionmaker(engine, expire_on_commit=False)
        ) as service:
            return await service.bootstrap_admin(
                email=email,
                tenant_id=tenant_id,
                tenant_name="AUTH06 tenant",
                display_name="AUTH06 Owner",
                password=password,
                ensure=ensure,
            )
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_bootstrap_create_login_and_ensure_is_strict_noop(
    test_db_url: str, monkeypatch: pytest.MonkeyPatch, auth_env: None
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, migration_url):
        monkeypatch.setenv("ICPE_AUTH_DATABASE_URL", url)
        get_settings.cache_clear()
        result = await _bootstrap(url)
        ensured = await _bootstrap(url, ensure=True, password=RESET_PASSWORD)
        assert ensured.ensured and not ensured.created
        async with _auth_db(url) as factory:
            async with factory() as session:
                await AuthRepository(session).set_tx_auth_context(tenant_id=result.tenant_id)
                tenant = await session.get(Tenant, result.tenant_id)
                user = await session.get(User, result.user_id)
                member = await session.scalar(select(TenantMembership))
                event = await session.scalar(
                    select(AuthSecurityEvent).where(
                        AuthSecurityEvent.event_type == "auth.admin.bootstrapped"
                    )
                )
                assert tenant is not None and tenant.name == "AUTH06 tenant"
                assert user is not None and user.status == "active"
                assert user.must_change_password is False and user.token_version == 1
                assert user.password_hash and user.password_hash.startswith("$argon2id$")
                assert member is not None and member.role == "owner" and member.is_default
                assert event is not None
            app = create_app()
            async with AsyncClient(
                transport=ASGITransport(app=app), base_url="http://testserver"
            ) as client:
                response = await client.post(
                    "/api/v1/auth/login",
                    json={"email": "owner@example.test", "password": INITIAL_PASSWORD},
                    headers={"Origin": "http://testserver"},
                )
                assert response.status_code == 200, response.text
            await dispose_engine()
            before = (
                tenant.name,
                user.password_hash,
                user.display_name,
                user.token_version,
                member.id,
            )
            monkeypatch.setattr("icpe.cli.getpass.getpass", lambda *_: pytest.fail("prompted"))
            from icpe.cli import main

            assert (
                await asyncio.to_thread(
                    main,
                    [
                        "auth",
                        "bootstrap-admin",
                        "--email",
                        "owner@example.test",
                        "--tenant-id",
                        "tenant-auth06",
                        "--tenant-name",
                        "Changed",
                        "--ensure",
                    ],
                )
                == 0
            )
            async with factory() as session:
                await AuthRepository(session).set_tx_auth_context(tenant_id=result.tenant_id)
                tenant2 = await session.get(Tenant, result.tenant_id)
                user2 = await session.get(User, result.user_id)
                member2 = await session.get(TenantMembership, member.id)
                assert tenant2 and user2 and member2
                assert (
                    tenant2.name,
                    user2.password_hash,
                    user2.display_name,
                    user2.token_version,
                    member2.id,
                ) == before


@pytest.mark.asyncio
async def test_bootstrap_rollback_and_concurrent_ensure(
    test_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, migration_url):

        async def fail(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("injected audit failure")

        with monkeypatch.context() as patch:
            patch.setattr(AuthRepository, "add_security_event", fail)
            with pytest.raises(RuntimeError):
                await _bootstrap(url)
            assert await _counts(migration_url) == (0, 0, 0)

    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, migration_url):
        results = await asyncio.gather(
            _bootstrap(url, ensure=True), _bootstrap(url, ensure=True), return_exceptions=True
        )
        assert sum(not isinstance(item, Exception) for item in results) == 2
        assert sum(getattr(item, "ensured", False) for item in results) == 1
        assert await _counts(migration_url) == (1, 1, 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("ensure", [False, True])
@pytest.mark.parametrize(
    ("state", "role", "user_status", "tenant_status", "membership_status"),
    [
        ("different_owner", "owner", "active", "active", "active"),
        ("empty_tenant", None, None, "active", None),
        ("admin_only", "admin", "active", "active", "active"),
        ("editor_only", "editor", "active", "active", "active"),
        ("other_tenant_email", "owner", "active", "active", "active"),
        ("disabled_user", "owner", "disabled", "active", "active"),
        ("suspended_user", "owner", "suspended", "active", "active"),
        ("suspended_member", "owner", "active", "active", "suspended"),
        ("invited_member", "owner", "active", "active", "invited"),
        ("suspended_tenant", "owner", "active", "suspended", "active"),
    ],
)
async def test_bootstrap_ensure_conflict_matrix(
    test_db_url: str,
    state: str,
    role: str | None,
    user_status: str | None,
    tenant_status: str,
    membership_status: str | None,
    ensure: bool,
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, migration_url):
        tenant_id = f"target-{state}"
        email = f"{state}@example.test"
        async with _auth_db(migration_url) as factory, factory() as session, session.begin():
            target_tenant = Tenant(
                id=tenant_id if state != "other_tenant_email" else f"target-{state}",
                name="Target",
                status=tenant_status,
            )
            session.add(target_tenant)
            if role is not None:
                seeded_email = (
                    "existing-owner@example.test" if state == "different_owner" else email
                )
                user = User(
                    email=seeded_email,
                    display_name="Conflict user",
                    password_hash="$argon2id$existing",
                    status=user_status or "active",
                )
                session.add(user)
                await session.flush()
                member_tenant_id = f"other-{state}" if state == "other_tenant_email" else tenant_id
                if state == "other_tenant_email":
                    session.add(Tenant(id=member_tenant_id, name="Other"))
                session.add(
                    TenantMembership(
                        user_id=user.id,
                        tenant_id=member_tenant_id,
                        role=role,
                        status=membership_status or "active",
                        is_default=True,
                    )
                )
        before = await _counts(migration_url)
        with pytest.raises(BootstrapConflictError):
            await _bootstrap(url, ensure=ensure, email=email, tenant_id=tenant_id)
        assert await _counts(migration_url) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", ["tenant", "email"])
async def test_bootstrap_existing_tenant_or_email_without_ensure_fails(
    test_db_url: str, existing: str
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, migration_url):
        async with _auth_db(migration_url) as factory, factory() as session, session.begin():
            if existing == "tenant":
                session.add(Tenant(id="tenant-auth06", name="Already exists"))
            else:
                session.add(
                    User(email="owner@example.test", display_name="Existing", status="active")
                )
        before = await _counts(migration_url)
        with pytest.raises(BootstrapConflictError):
            await _bootstrap(url, ensure=False)
        assert await _counts(migration_url) == before


@pytest.mark.asyncio
async def test_concurrent_bootstrap_without_ensure_has_one_winner(test_db_url: str) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, migration_url):
        results = await asyncio.gather(_bootstrap(url), _bootstrap(url), return_exceptions=True)
        from icpe.services.operator_auth_service import BootstrapConflictError

        assert sum(not isinstance(item, Exception) for item in results) == 1
        assert sum(isinstance(item, BootstrapConflictError) for item in results) == 1
        assert await _counts(migration_url) == (1, 1, 1)


@pytest.mark.asyncio
async def test_bootstrap_validation_and_cli_help(
    test_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, _migration):
        monkeypatch.setenv("ICPE_AUTH_DATABASE_URL", url)
        get_settings.cache_clear()
        from icpe.cli import main

        with pytest.raises(SystemExit) as exc:
            main(
                [
                    "auth",
                    "bootstrap-admin",
                    "--email",
                    "a@b.test",
                    "--tenant-id",
                    "t",
                    "--tenant-name",
                    "t",
                    "--password",
                    "secret",
                ]
            )
        assert exc.value.code == 2
        for password in ("", "short", "x" * 129):
            with pytest.raises(BootstrapValidationError):
                await _bootstrap(url, password=password)
        assert (
            await asyncio.to_thread(
                lambda: subprocess.run(
                    [sys.executable, "-m", "icpe.cli", "auth", "--help"],
                    cwd=BACKEND_DIR,
                    capture_output=True,
                    text=True,
                    env={**os.environ, "ICPE_AUTH_DATABASE_URL": url},
                    check=False,
                )
            )
        ).returncode == 0


def test_cli_module_and_console_help_flags() -> None:
    environment = {**os.environ, "ICPE_ENV": "test"}
    entrypoints = ([str(CLI)], [sys.executable, "-m", "icpe.cli"])
    help_flags = {
        "bootstrap-admin": (
            "--email",
            "--tenant-id",
            "--tenant-name",
            "--ensure",
            "--password-stdin",
            "--password-file",
        ),
        "reset-password": (
            "--email",
            "--operator",
            "--reason",
            "--no-must-change-password",
            "--password-stdin",
            "--password-file",
        ),
    }
    for entrypoint in entrypoints:
        for subcommand, flags in help_flags.items():
            result = subprocess.run(
                [*entrypoint, "auth", subcommand, "--help"],
                cwd=BACKEND_DIR,
                capture_output=True,
                text=True,
                env=environment,
            )
            assert result.returncode == 0
            assert all(flag in result.stdout for flag in flags)
            assert "--password " not in result.stdout
            assert "secret" not in (result.stdout + result.stderr).lower()


@pytest.mark.asyncio
async def test_operator_reset_mutates_hash_version_audit_and_all_sessions(
    test_db_url: str,
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, _migration):
        result = await _bootstrap(url)
        engine = create_async_engine(url, pool_size=4, max_overflow=4)
        factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        service = OperatorAuthService(session_factory=factory)
        now = datetime.datetime.now(datetime.UTC)
        async with factory() as session, session.begin():
            session.add_all(
                [
                    RefreshToken(
                        id=f"refresh-{i}",
                        user_id=result.user_id,
                        tenant_id=result.tenant_id,
                        family_id=f"family-{i}",
                        token_hash=f"{i:064x}",
                        family_created_at=now,
                        expires_at=now + datetime.timedelta(days=1),
                    )
                    for i in range(2)
                ]
            )
        reset = await service.reset_password(
            email="owner@example.test",
            operator="ops",
            reason="verified recovery",
            new_password=RESET_PASSWORD,
        )
        assert reset.token_version == 2 and reset.revoked_sessions == 2
        async with factory() as session:
            user = await session.get(User, result.user_id)
            tokens = (await session.scalars(select(RefreshToken))).all()
            event = await session.scalar(
                select(AuthSecurityEvent).where(
                    AuthSecurityEvent.event_type == "auth.password.operator_reset"
                )
            )
            assert user and user.token_version == 2 and user.must_change_password
            assert user.password_hash and user.password_hash.startswith("$argon2id$")
            assert len(tokens) == 2 and all(
                token.revoked_at and token.revoke_reason == "password_reset" for token in tokens
            )
            assert event and event.tenant_id == result.tenant_id and event.user_id == result.user_id
            assert event.details_json["token_version"] == 2
        await service.aclose()
        await engine.dispose()


@pytest.mark.asyncio
async def test_both_cli_entrypoints_bootstrap_using_stdin(test_db_url: str) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, _migration):
        environment = {
            **os.environ,
            "ICPE_ENV": "test",
            "ICPE_AUTH_DATABASE_URL": url,
            "ICPE_AUTH_MODE": "bearer_jwt",
        }
        invocations = (
            [
                "uv",
                "run",
                "--no-sync",
                "icpe",
                "auth",
                "bootstrap-admin",
                "--email",
                "cli-one@example.test",
                "--tenant-id",
                "cli-one",
                "--tenant-name",
                "CLI One",
                "--password-stdin",
            ],
            [
                "uv",
                "run",
                "--no-sync",
                "python",
                "-m",
                "icpe.cli",
                "auth",
                "bootstrap-admin",
                "--email",
                "cli-two@example.test",
                "--tenant-id",
                "cli-two",
                "--tenant-name",
                "CLI Two",
                "--password-stdin",
            ],
        )
        for invocation in invocations:
            output = await asyncio.to_thread(
                subprocess.run,
                invocation,
                cwd=BACKEND_DIR,
                input=INITIAL_PASSWORD + "\n",
                capture_output=True,
                text=True,
                env=environment,
                check=False,
            )
            assert output.returncode == 0, output.stderr
            assert INITIAL_PASSWORD not in output.stdout + output.stderr


@pytest.mark.asyncio
async def test_cli_password_files_enforce_owner_only_regular_files(
    test_db_url: str, tmp_path: Path
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, _migration):
        environment = {
            **os.environ,
            "ICPE_ENV": "test",
            "ICPE_AUTH_DATABASE_URL": url,
            "ICPE_AUTH_MODE": "bearer_jwt",
        }
        password_file = tmp_path / "password.txt"
        password_file.write_text(INITIAL_PASSWORD, encoding="utf-8")
        invocation = [
            str(CLI),
            "auth",
            "bootstrap-admin",
            "--email",
            "file@example.test",
            "--tenant-id",
            "file-tenant",
            "--tenant-name",
            "File tenant",
            "--password-file",
            str(password_file),
        ]
        password_file.chmod(0o600)
        created = await asyncio.to_thread(
            subprocess.run,
            invocation,
            cwd=BACKEND_DIR,
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )
        assert created.returncode == 0, created.stderr

        password_file.chmod(0o644)
        reset_invocation = [
            str(CLI),
            "auth",
            "reset-password",
            "--email",
            "file@example.test",
            "--operator",
            "ops",
            "--reason",
            "ticket",
            "--password-file",
            str(password_file),
        ]
        rejected = await asyncio.to_thread(
            subprocess.run,
            reset_invocation,
            cwd=BACKEND_DIR,
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )
        assert rejected.returncode == 1
        password_file.chmod(0o600)
        directory_reset = [*reset_invocation[:-1], str(tmp_path)]
        rejected_directory = await asyncio.to_thread(
            subprocess.run,
            directory_reset,
            cwd=BACKEND_DIR,
            capture_output=True,
            text=True,
            env=environment,
            check=False,
        )
        assert rejected_directory.returncode == 1


@pytest.mark.asyncio
async def test_cli_getpass_bootstrap_reset_and_confirmation_mismatch(
    test_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, migration_url):
        monkeypatch.setenv("ICPE_AUTH_DATABASE_URL", url)
        monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
        get_settings.cache_clear()
        from icpe.cli import main

        answers = iter([INITIAL_PASSWORD, INITIAL_PASSWORD])
        monkeypatch.setattr("icpe.cli.getpass.getpass", lambda *_: next(answers))
        bootstrap_result = await asyncio.to_thread(
            main,
            [
                "auth",
                "bootstrap-admin",
                "--email",
                "prompt@example.test",
                "--tenant-id",
                "prompt-tenant",
                "--tenant-name",
                "Prompt tenant",
            ],
        )
        assert bootstrap_result == 0

        answers = iter([RESET_PASSWORD, RESET_PASSWORD])
        monkeypatch.setattr("icpe.cli.getpass.getpass", lambda *_: next(answers))
        reset_result = await asyncio.to_thread(
            main,
            [
                "auth",
                "reset-password",
                "--email",
                "prompt@example.test",
                "--operator",
                "ops",
                "--reason",
                "verified recovery",
            ],
        )
        assert reset_result == 0

        before = await _counts(migration_url)
        answers = iter([INITIAL_PASSWORD, RESET_PASSWORD])
        monkeypatch.setattr("icpe.cli.getpass.getpass", lambda *_: next(answers))
        mismatch_result = await asyncio.to_thread(
            main,
            [
                "auth",
                "reset-password",
                "--email",
                "prompt@example.test",
                "--operator",
                "ops",
                "--reason",
                "verified recovery",
            ],
        )
        assert mismatch_result == 1
        assert await _counts(migration_url) == before


@pytest.mark.asyncio
async def test_reset_validation_flags_and_unknown_email_are_private(
    test_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, migration_url):
        monkeypatch.setenv("ICPE_AUTH_DATABASE_URL", url)
        monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
        get_settings.cache_clear()
        from icpe.cli import main

        for missing in ("--operator", "--reason"):
            argv = ["auth", "reset-password", "--email", "unknown@example.test"]
            if missing == "--operator":
                argv.extend(["--reason", "ticket"])
            else:
                argv.extend(["--operator", "ops"])
            with pytest.raises(SystemExit) as exc:
                main(argv)
            assert exc.value.code == 2

        await _bootstrap(url)
        before = await _counts(migration_url)
        for operator, reason in (("  ", "ticket"), ("ops", "  ")):
            monkeypatch.setattr("sys.stdin", io.StringIO(RESET_PASSWORD + "\n"))
            result = await asyncio.to_thread(
                main,
                [
                    "auth",
                    "reset-password",
                    "--email",
                    "owner@example.test",
                    "--operator",
                    operator,
                    "--reason",
                    reason,
                    "--password-stdin",
                ],
            )
            assert result == 1
        for password in ("x" * 11, "x" * 129):
            monkeypatch.setattr("sys.stdin", io.StringIO(password + "\n"))
            result = await asyncio.to_thread(
                main,
                [
                    "auth",
                    "reset-password",
                    "--email",
                    "owner@example.test",
                    "--operator",
                    "ops",
                    "--reason",
                    "ticket",
                    "--password-stdin",
                ],
            )
            assert result == 1
        assert await _counts(migration_url) == before

        unknown = "missing-private@example.test"
        monkeypatch.setattr("sys.stdin", io.StringIO(RESET_PASSWORD + "\n"))
        result = await asyncio.to_thread(
            main,
            [
                "auth",
                "reset-password",
                "--email",
                unknown,
                "--operator",
                "ops",
                "--reason",
                "ticket",
                "--password-stdin",
            ],
        )
        captured = capsys.readouterr()
        assert result == 1
        assert "Password reset failed" in captured.err
        assert all(
            term not in captured.err.lower()
            for term in ("not found", "does not exist", "unknown_email")
        )
        async with _auth_db(migration_url) as factory, factory() as session:
            event = await session.scalar(
                select(AuthSecurityEvent).where(
                    AuthSecurityEvent.event_type == "auth.password.operator_reset_failed"
                )
            )
            assert event and event.email_hash == hash_email(unknown)
            assert unknown not in json.dumps(event.details_json)
            assert RESET_PASSWORD not in json.dumps(event.details_json)


@pytest.mark.asyncio
async def test_operator_reset_end_to_end_invalidates_login_access_and_refresh(
    test_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, _migration):
        private_pem, public_pem = generate_ed25519_pem_pair()
        for name, value in {
            "ICPE_AUTH_DATABASE_URL": url,
            "ICPE_AUTH_MODE": "bearer_jwt",
            "ICPE_JWT_ACTIVE_KID": "auth06-k1",
            "ICPE_JWT_PRIVATE_KEY_PEM": private_pem,
            "ICPE_JWT_VERIFICATION_KEYS": json.dumps({"auth06-k1": public_pem}),
            "ICPE_AUTHZ_CACHE_TTL_SECONDS": "0",
        }.items():
            monkeypatch.setenv(name, value)
        get_settings.cache_clear()
        await _bootstrap(url)
        app = create_app()
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://testserver"
        ) as client:
            origin = {"Origin": "http://testserver"}
            login = await client.post(
                "/api/v1/auth/login",
                json={"email": "owner@example.test", "password": INITIAL_PASSWORD},
                headers=origin,
            )
            assert login.status_code == 200, login.text
            old_access = login.json()["access_token"]
            old_refresh_cookie = login.cookies.get("icpe_refresh")
            csrf_cookie = login.cookies.get("icpe_csrf")
            assert old_refresh_cookie and csrf_cookie
            await dispose_engine()
            monkeypatch.setattr("sys.stdin", io.StringIO(RESET_PASSWORD + "\n"))
            cli_result = await asyncio.to_thread(
                __import__("icpe.cli", fromlist=["main"]).main,
                [
                    "auth",
                    "reset-password",
                    "--email",
                    "owner@example.test",
                    "--operator",
                    "ops",
                    "--reason",
                    "verified recovery",
                    "--password-stdin",
                ],
            )
            assert cli_result == 0
            old_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "owner@example.test", "password": INITIAL_PASSWORD},
                headers=origin,
            )
            assert old_login.status_code == 401
            new_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "owner@example.test", "password": RESET_PASSWORD},
                headers=origin,
            )
            assert new_login.status_code == 200, new_login.text
            assert new_login.json()["user"]["must_change_password"] is True
            me = await client.get(
                "/api/v1/auth/me", headers={"Authorization": f"Bearer {old_access}"}
            )
            assert me.status_code == 401
            refresh = await client.post(
                "/api/v1/auth/refresh",
                headers={"Origin": "http://testserver", "X-CSRF-Token": csrf_cookie},
                cookies={"icpe_refresh": old_refresh_cookie, "icpe_csrf": csrf_cookie},
            )
            assert refresh.status_code == 401
            await dispose_engine()
            monkeypatch.setattr("sys.stdin", io.StringIO(RESET_PASSWORD + "\n"))
            no_change = await asyncio.to_thread(
                __import__("icpe.cli", fromlist=["main"]).main,
                [
                    "auth",
                    "reset-password",
                    "--email",
                    "owner@example.test",
                    "--operator",
                    "ops",
                    "--reason",
                    "verified recovery",
                    "--no-must-change-password",
                    "--password-stdin",
                ],
            )
            assert no_change == 0
            flagged_login = await client.post(
                "/api/v1/auth/login",
                json={"email": "owner@example.test", "password": RESET_PASSWORD},
                headers=origin,
            )
            assert flagged_login.status_code == 200
            assert flagged_login.json()["user"]["must_change_password"] is False


@pytest.mark.asyncio
async def test_operator_reset_rolls_back_all_mutations_when_audit_fails(
    test_db_url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, migration_url):
        result = await _bootstrap(url)
        now = datetime.datetime.now(datetime.UTC)
        async with _auth_db(url) as factory:
            async with factory() as session, session.begin():
                session.add(
                    RefreshToken(
                        id="rollback-refresh",
                        user_id=result.user_id,
                        tenant_id=result.tenant_id,
                        family_id="rollback-family",
                        token_hash="a" * 64,
                        family_created_at=now,
                        expires_at=now + datetime.timedelta(days=1),
                    )
                )
            async with factory() as session:
                user = await session.get(User, result.user_id)
                assert user
                before_hash, before_version = user.password_hash, user.token_version
                event_count = await session.scalar(
                    select(func.count()).select_from(AuthSecurityEvent)
                )

        async def fail(*_args: Any, **_kwargs: Any) -> None:
            raise RuntimeError("injected audit failure")

        service = OperatorAuthService(session_factory=factory)
        with monkeypatch.context() as patch:
            patch.setattr(AuthRepository, "add_security_event", fail)
            with pytest.raises(RuntimeError):
                await service.reset_password(
                    email="owner@example.test",
                    operator="ops",
                    reason="ticket",
                    new_password=RESET_PASSWORD,
                )
        await service.aclose()
        async with factory() as session:
            user = await session.get(User, result.user_id)
            token = await session.get(RefreshToken, "rollback-refresh")
            new_event_count = await session.scalar(
                select(func.count()).select_from(AuthSecurityEvent)
            )
            assert user and (user.password_hash, user.token_version) == (
                before_hash,
                before_version,
            )
            assert token and token.revoked_at is None
            assert new_event_count == event_count
        await dispose_engine()


@pytest.mark.asyncio
async def test_operator_cli_never_leaks_passwords_hashes_or_tracebacks(
    test_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, _migration):
        monkeypatch.setenv("ICPE_AUTH_DATABASE_URL", url)
        monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
        get_settings.cache_clear()
        await _bootstrap(url)
        from icpe.cli import main

        caplog.set_level("DEBUG")
        monkeypatch.setattr("sys.stdin", io.StringIO(RESET_PASSWORD + "\n"))
        assert (
            await asyncio.to_thread(
                main,
                [
                    "auth",
                    "reset-password",
                    "--email",
                    "owner@example.test",
                    "--operator",
                    "ops",
                    "--reason",
                    "ticket",
                    "--password-stdin",
                ],
            )
            == 0
        )
        successful = capsys.readouterr()
        assert "Password reset completed" in successful.out

        monkeypatch.setattr("sys.stdin", io.StringIO("too-short\n"))
        assert (
            await asyncio.to_thread(
                main,
                [
                    "auth",
                    "reset-password",
                    "--email",
                    "owner@example.test",
                    "--operator",
                    "ops",
                    "--reason",
                    "ticket",
                    "--password-stdin",
                ],
            )
            == 1
        )
        rejected = capsys.readouterr()

        async def unexpected(*_args: Any, **_kwargs: Any) -> Any:
            raise RuntimeError(f"unexpected failure {INITIAL_PASSWORD}")

        with monkeypatch.context() as patch:
            patch.setattr(OperatorAuthService, "reset_password", unexpected)
            monkeypatch.setattr("sys.stdin", io.StringIO(RESET_PASSWORD + "\n"))
            assert (
                await asyncio.to_thread(
                    main,
                    [
                        "auth",
                        "reset-password",
                        "--email",
                        "owner@example.test",
                        "--operator",
                        "ops",
                        "--reason",
                        "ticket",
                        "--password-stdin",
                    ],
                )
                == 1
            )
        unexpected_output = capsys.readouterr()

        async with _auth_db(url) as factory, factory() as session:
            user = await session.scalar(select(User).where(User.email == "owner@example.test"))
            assert user and user.password_hash
            stored_hash = user.password_hash
        transcript = "\n".join(
            [
                successful.out,
                successful.err,
                rejected.out,
                rejected.err,
                unexpected_output.out,
                unexpected_output.err,
                caplog.text,
            ]
        )
        for secret in (INITIAL_PASSWORD, RESET_PASSWORD, "too-short", stored_hash):
            assert secret not in transcript
        assert "Traceback" not in transcript


def test_cli_rejects_password_stdin_on_tty_before_reading_password(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import pty

    from icpe.cli import main

    class _FakeTtyStdin:
        def isatty(self) -> bool:
            return True

        def readline(self) -> str:
            raise AssertionError("password must not be read from TTY stdin")

    monkeypatch.setattr("sys.stdin", _FakeTtyStdin())
    for argv in (
        [
            "auth",
            "bootstrap-admin",
            "--email",
            "tty@example.test",
            "--tenant-id",
            "tty-tenant",
            "--tenant-name",
            "TTY Tenant",
            "--password-stdin",
        ],
        [
            "auth",
            "reset-password",
            "--email",
            "tty@example.test",
            "--operator",
            "ops",
            "--reason",
            "ticket",
            "--password-stdin",
        ],
    ):
        assert main(argv) == 1
        captured = capsys.readouterr()
        assert captured.out == ""
        assert "masked prompt" in captured.err

    master_fd, slave_fd = pty.openpty()
    try:
        pty_proc = subprocess.run(
            [
                str(CLI),
                "auth",
                "bootstrap-admin",
                "--email",
                "tty@example.test",
                "--tenant-id",
                "tty-tenant",
                "--tenant-name",
                "TTY Tenant",
                "--password-stdin",
            ],
            cwd=BACKEND_DIR,
            stdin=slave_fd,
            capture_output=True,
            text=True,
            env={**os.environ, "ICPE_ENV": "test"},
            check=False,
        )
    finally:
        os.close(slave_fd)
        os.close(master_fd)
    assert pty_proc.returncode == 1
    assert "masked prompt" in pty_proc.stderr


@pytest.mark.asyncio
async def test_cli_piped_non_tty_stdin_works_for_bootstrap_and_reset(
    test_db_url: str,
) -> None:
    async with _isolated_0004_auth_lookup_env(test_db_url) as (_db, url, _migration):
        env = {
            **os.environ,
            "ICPE_ENV": "test",
            "ICPE_AUTH_DATABASE_URL": url,
            "ICPE_AUTH_MODE": "bearer_jwt",
        }
        bootstrap_proc = await asyncio.to_thread(
            subprocess.run,
            [
                str(CLI),
                "auth",
                "bootstrap-admin",
                "--email",
                "piped@example.test",
                "--tenant-id",
                "piped-tenant",
                "--tenant-name",
                "Piped Tenant",
                "--password-stdin",
            ],
            cwd=BACKEND_DIR,
            input=INITIAL_PASSWORD + "\n",
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert bootstrap_proc.returncode == 0, bootstrap_proc.stderr
        reset_proc = await asyncio.to_thread(
            subprocess.run,
            [
                str(CLI),
                "auth",
                "reset-password",
                "--email",
                "piped@example.test",
                "--operator",
                "ops",
                "--reason",
                "piped reset check",
                "--password-stdin",
            ],
            cwd=BACKEND_DIR,
            input=RESET_PASSWORD + "\n",
            capture_output=True,
            text=True,
            env=env,
            check=False,
        )
        assert reset_proc.returncode == 0, reset_proc.stderr
        assert INITIAL_PASSWORD not in bootstrap_proc.stdout + bootstrap_proc.stderr
        assert RESET_PASSWORD not in reset_proc.stdout + reset_proc.stderr

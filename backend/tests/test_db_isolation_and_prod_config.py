"""Tests for isolated test DB guards, env isolation, and fail-closed production settings."""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import cast

import asyncpg  # type: ignore[import-untyped]
import psycopg
import pytest
from alembic import command
from alembic.config import Config
from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import DBAPIError
from sqlalchemy.exc import TimeoutError as SQLAlchemyTimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.api.deps import get_vault
from icpe.config import (
    Settings,
    derive_sync_database_url,
    get_settings,
    validate_test_database_url,
)
from icpe.db.session import dispose_engine, get_auth_db, get_auth_engine, get_engine
from icpe.main import create_app
from icpe.security.secrets import CredentialVault


def _generate_ed25519_env(kid: str = "prod-k1") -> tuple[str, str, str]:
    priv = Ed25519PrivateKey.generate()
    priv_pem = priv.private_bytes(Encoding.PEM, PrivateFormat.PKCS8, NoEncryption()).decode("utf-8")
    pub_pem = (
        priv.public_key()
        .public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
        .decode("utf-8")
    )
    return kid, priv_pem, json.dumps({kid: pub_pem})


@pytest.mark.parametrize(
    "valid_url",
    [
        "postgresql+asyncpg://icpe:pw@localhost:5433/icpe_test",
        "postgresql+asyncpg://icpe:pw@postgres:5432/icpe_mig_ci_test",
        "postgresql://icpe:pw@localhost:5432/tenant_isolation_test",
    ],
)
def test_validate_test_database_url_accepts_isolated_test_dbs(valid_url: str) -> None:
    assert validate_test_database_url(valid_url) == valid_url


@pytest.mark.parametrize(
    "unsafe_url",
    [
        None,
        "",
        "   ",
        "not-a-database-url",
        "sqlite+aiosqlite:///:memory:",
        "postgresql+asyncpg://icpe:pw@localhost:5433",
        "postgresql+asyncpg://icpe:pw@localhost:5433/icpe_dev",
        "postgresql+asyncpg://icpe:pw@localhost:5433/icpe_prod",
        "postgresql+asyncpg://icpe:pw@localhost:5433/production_db",
        "postgresql+asyncpg://icpe:pw@localhost:5433/icpe_staging",
        "postgresql+asyncpg://icpe:pw@localhost:5433/stage_test",
        "postgresql+asyncpg://icpe:pw@localhost:5433/icpe_dev_test",
        "postgresql+asyncpg://icpe:pw@localhost:5433/icpe",
        "postgresql+asyncpg://icpe:pw@localhost:5433/random_name",
    ],
)
def test_validate_test_database_url_rejects_missing_or_unsafe_targets(
    unsafe_url: str | None,
) -> None:
    with pytest.raises(ValueError):
        validate_test_database_url(unsafe_url)


def test_destructive_guard_never_falls_back_to_generic_database_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(
        "DATABASE_URL",
        "postgresql+asyncpg://icpe:pw@localhost:5433/icpe_dev",
    )
    monkeypatch.delenv("ICPE_TEST_DATABASE_URL", raising=False)
    with pytest.raises(ValueError, match="ICPE_TEST_DATABASE_URL"):
        validate_test_database_url(os.environ.get("ICPE_TEST_DATABASE_URL"))


def test_test_environment_ignores_dotenv_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent_env = tmp_path / ".env"
    parent_env.write_text(
        "NINE_ROUTER_API_KEY=leaked-parent-key\n"
        "DATABASE_URL=postgresql+asyncpg://u:p@localhost:5433/icpe_dev\n",
        encoding="utf-8",
    )
    child_dir = tmp_path / "backend"
    child_dir.mkdir()
    (child_dir / ".env").write_text("JEV_API_KEY=leaked-local-key\n", encoding="utf-8")

    monkeypatch.chdir(child_dir)
    monkeypatch.setenv("ICPE_ENV", "test")
    monkeypatch.delenv("NINE_ROUTER_API_KEY", raising=False)
    monkeypatch.delenv("JEV_API_KEY", raising=False)
    get_settings.cache_clear()
    try:
        settings = get_settings()
        assert settings.icpe_env == "test"
        assert settings.nine_router_api_key == ""
        assert settings.jev_api_key == ""
    finally:
        get_settings.cache_clear()


def test_production_config_rejects_dev_header_mode() -> None:
    fernet_key = Fernet.generate_key().decode("utf-8")
    kid, priv_pem, vkeys_json = _generate_ed25519_env()
    with pytest.raises(ValidationError, match="bearer_jwt"):
        Settings(
            _env_file=None,
            icpe_env="production",
            icpe_auth_mode="dev_header",
            icpe_credential_encryption_key=fernet_key,
            icpe_auth_database_url="postgresql+asyncpg://icpe_auth_login:strong-prod-pass-123@db:5432/icpe_prod",
            icpe_jwt_active_kid=kid,
            icpe_jwt_private_key_pem=priv_pem,
            icpe_jwt_verification_keys=vkeys_json,
        )


@pytest.mark.parametrize("bad_ttl", [-1, 31, 120])
def test_authz_cache_ttl_bounds_enforced_globally(bad_ttl: int) -> None:
    with pytest.raises(ValidationError, match="ICPE_AUTHZ_CACHE_TTL_SECONDS"):
        Settings(_env_file=None, icpe_env="development", icpe_authz_cache_ttl_seconds=bad_ttl)


@pytest.mark.parametrize("bad_key", ["", "not-a-valid-fernet-key", "c2hvcnQ="])
def test_production_config_rejects_missing_or_invalid_encryption_key(bad_key: str) -> None:
    kid, priv_pem, vkeys_json = _generate_ed25519_env()
    with pytest.raises(ValidationError, match="ICPE_CREDENTIAL_ENCRYPTION_KEY") as exc_info:
        Settings(
            _env_file=None,
            icpe_env="production",
            icpe_auth_mode="bearer_jwt",
            icpe_credential_encryption_key=bad_key,
            icpe_auth_database_url="postgresql+asyncpg://icpe_auth_login:strong-prod-pass-123@db:5432/icpe_prod",
            icpe_jwt_active_kid=kid,
            icpe_jwt_private_key_pem=priv_pem,
            icpe_jwt_verification_keys=vkeys_json,
        )
    if bad_key:
        assert bad_key not in str(exc_info.value)


def test_production_create_app_fails_closed_on_incomplete_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ICPE_ENV", "production")
    monkeypatch.setenv("ICPE_AUTH_MODE", "dev_header")
    monkeypatch.delenv("ICPE_CREDENTIAL_ENCRYPTION_KEY", raising=False)
    get_settings.cache_clear()
    try:
        with pytest.raises(ValidationError):
            create_app()
    finally:
        monkeypatch.setenv("ICPE_ENV", "test")
        monkeypatch.setenv("ICPE_AUTH_MODE", "dev_header")
        get_settings.cache_clear()


def test_production_valid_config_and_vault_succeed(monkeypatch: pytest.MonkeyPatch) -> None:
    fernet_key = Fernet.generate_key().decode("utf-8")
    kid, priv_pem, vkeys_json = _generate_ed25519_env()
    auth_db_url = "postgresql+asyncpg://icpe_auth_login:strong-prod-pass-123@db:5432/icpe_prod"
    runtime_db_url = (
        "postgresql+asyncpg://icpe_app_runtime:strong-runtime-pass-456@db:5432/icpe_prod"
    )
    settings = Settings(
        _env_file=None,
        icpe_env="production",
        icpe_auth_mode="bearer_jwt",
        icpe_cors_origins="https://app.example.com",
        redis_url="rediss://redis.internal:6380/0",
        icpe_credential_encryption_key=fernet_key,
        icpe_auth_database_url=auth_db_url,
        database_url=runtime_db_url,
        icpe_jwt_active_kid=kid,
        icpe_jwt_private_key_pem=priv_pem,
        icpe_jwt_verification_keys=vkeys_json,
        minio_endpoint="minio.internal:9000",
        minio_use_ssl=True,
        minio_access_key="prod-minio-access-key",
        minio_secret_key="prod-minio-secret-key-123",
    )
    vault = get_vault(settings)
    assert vault.is_ephemeral is False

    token = vault.encrypt_dict({"api_key": "value"})
    assert vault.decrypt_dict(token) == {"api_key": "value"}

    monkeypatch.setenv("ICPE_ENV", "production")
    monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
    monkeypatch.setenv("ICPE_CORS_ORIGINS", "https://app.example.com")
    monkeypatch.setenv("REDIS_URL", "rediss://redis.internal:6380/0")
    monkeypatch.setenv("ICPE_CREDENTIAL_ENCRYPTION_KEY", fernet_key)
    monkeypatch.setenv("ICPE_AUTH_DATABASE_URL", auth_db_url)
    monkeypatch.setenv("DATABASE_URL", runtime_db_url)
    monkeypatch.setenv("ICPE_JWT_ACTIVE_KID", kid)
    monkeypatch.setenv("ICPE_JWT_PRIVATE_KEY_PEM", priv_pem)
    monkeypatch.setenv("ICPE_JWT_VERIFICATION_KEYS", vkeys_json)
    monkeypatch.setenv("MINIO_ENDPOINT", "minio.internal:9000")
    monkeypatch.setenv("MINIO_USE_SSL", "true")
    monkeypatch.setenv("MINIO_ACCESS_KEY", "prod-minio-access-key")
    monkeypatch.setenv("MINIO_SECRET_KEY", "prod-minio-secret-key-123")
    get_settings.cache_clear()
    try:
        app = create_app()
        assert app.title == "ICPE SEO Intelligence API"
    finally:
        monkeypatch.setenv("ICPE_ENV", "test")
        monkeypatch.setenv("ICPE_AUTH_MODE", "dev_header")
        for var in (
            "ICPE_CORS_ORIGINS",
            "REDIS_URL",
            "ICPE_CREDENTIAL_ENCRYPTION_KEY",
            "ICPE_AUTH_DATABASE_URL",
            "DATABASE_URL",
            "ICPE_JWT_ACTIVE_KID",
            "ICPE_JWT_PRIVATE_KEY_PEM",
            "ICPE_JWT_VERIFICATION_KEYS",
        ):
            monkeypatch.delenv(var, raising=False)
        get_settings.cache_clear()


def test_credential_vault_disallow_ephemeral_raises() -> None:
    with pytest.raises(ValueError, match="ICPE_CREDENTIAL_ENCRYPTION_KEY"):
        CredentialVault(key="", fallback_seed="any-seed", allow_ephemeral=False)

    with pytest.raises(ValueError, match="Invalid credential encryption key"):
        CredentialVault(key="bad-key-value", allow_ephemeral=True)


def test_dev_defaults_still_work_without_production_secrets() -> None:
    dev_settings = Settings(_env_file=None, icpe_env="development")
    assert dev_settings.icpe_auth_mode == "dev_header"
    assert dev_settings.icpe_jwt_leeway_seconds == 10
    assert dev_settings.icpe_authz_cache_ttl_seconds == 30
    assert not hasattr(dev_settings, "icpe_jwt_secret")
    assert not hasattr(dev_settings, "icpe_jwt_algorithm")
    vault = get_vault(dev_settings)
    assert vault.is_ephemeral is True

    # Vault development fallback derivation must be independent of JWT signing keys.
    _kid, priv_pem, vkeys_json = _generate_ed25519_env("dev-k1")
    dev_with_jwt = Settings(
        _env_file=None,
        icpe_env="development",
        icpe_jwt_active_kid="dev-k1",
        icpe_jwt_private_key_pem=priv_pem,
        icpe_jwt_verification_keys=vkeys_json,
    )
    ciphertext = vault.encrypt_dict({"secret": "val"})
    assert get_vault(dev_with_jwt).decrypt_dict(ciphertext) == {"secret": "val"}


@pytest.mark.parametrize("bad_leeway", [-1, 16, 60])
def test_leeway_bounds_enforced_globally(bad_leeway: int) -> None:
    with pytest.raises(ValidationError, match="ICPE_JWT_LEEWAY_SECONDS"):
        Settings(_env_file=None, icpe_env="development", icpe_jwt_leeway_seconds=bad_leeway)


def test_production_config_rejects_missing_or_insecure_auth_db_url() -> None:
    fernet_key = Fernet.generate_key().decode("utf-8")
    kid, priv_pem, vkeys_json = _generate_ed25519_env()
    with pytest.raises(ValidationError, match="ICPE_AUTH_DATABASE_URL"):
        Settings(
            _env_file=None,
            icpe_env="production",
            icpe_auth_mode="bearer_jwt",
            icpe_credential_encryption_key=fernet_key,
            icpe_auth_database_url="",
            icpe_jwt_active_kid=kid,
            icpe_jwt_private_key_pem=priv_pem,
            icpe_jwt_verification_keys=vkeys_json,
        )

    secret_db_url = "postgresql+asyncpg://icpe_auth_login:icpe_dev_password@db:5432/icpe_prod"
    with pytest.raises(ValidationError, match="ICPE_AUTH_DATABASE_URL") as exc_info:
        Settings(
            _env_file=None,
            icpe_env="production",
            icpe_auth_mode="bearer_jwt",
            icpe_credential_encryption_key=fernet_key,
            icpe_auth_database_url=secret_db_url,
            icpe_jwt_active_kid=kid,
            icpe_jwt_private_key_pem=priv_pem,
            icpe_jwt_verification_keys=vkeys_json,
        )
    assert "icpe_dev_password" not in str(exc_info.value)


@pytest.mark.parametrize("password", ["icpe_dev_password", "short"])
def test_production_config_rejects_weak_runtime_database_password(password: str) -> None:
    fernet_key = Fernet.generate_key().decode("utf-8")
    kid, priv_pem, vkeys_json = _generate_ed25519_env()
    runtime_url = f"postgresql+asyncpg://icpe_app_runtime:{password}@db:5432/icpe_prod"
    auth_url = "postgresql+asyncpg://icpe_auth_login:strong-auth-pass-123@db:5432/icpe_prod"
    with pytest.raises(ValidationError, match="DATABASE_URL") as exc_info:
        Settings(
            _env_file=None,
            icpe_env="production",
            icpe_auth_mode="bearer_jwt",
            icpe_credential_encryption_key=fernet_key,
            database_url=runtime_url,
            icpe_auth_database_url=auth_url,
            icpe_jwt_active_kid=kid,
            icpe_jwt_private_key_pem=priv_pem,
            icpe_jwt_verification_keys=vkeys_json,
        )
    assert password not in str(exc_info.value)
    assert password not in repr(exc_info.value)


@pytest.mark.parametrize(
    ("runtime_url", "auth_url"),
    [
        (
            "postgresql+asyncpg://icpe_app_runtime:runtime-pass-123@db:5432/icpe_prod",
            "postgresql+asyncpg://icpe_app_runtime:runtime-pass-123@db:5432/icpe_prod",
        ),
        (
            "postgresql+asyncpg://same_role:runtime-pass-123@db:5432/icpe_prod",
            "postgresql+asyncpg://same_role:auth-pass-12345@db:5432/icpe_prod",
        ),
        (
            "postgresql+asyncpg://icpe_app_runtime:runtime-pass-123@db:5432/icpe_prod?user=icpe_migrator",
            "postgresql+asyncpg://icpe_auth_login:auth-pass-12345@db:5432/icpe_prod",
        ),
        (
            "postgresql+asyncpg://icpe_app_runtime:runtime-pass-123@db:5432/icpe_prod",
            "postgresql+asyncpg://icpe_auth_login:auth-pass-12345@db:5432/icpe_prod?password=override",
        ),
    ],
)
def test_production_config_rejects_shared_database_identity(
    runtime_url: str, auth_url: str
) -> None:
    fernet_key = Fernet.generate_key().decode("utf-8")
    kid, priv_pem, vkeys_json = _generate_ed25519_env()
    with pytest.raises(ValidationError) as exc_info:
        Settings(
            _env_file=None,
            icpe_env="production",
            icpe_auth_mode="bearer_jwt",
            icpe_credential_encryption_key=fernet_key,
            database_url=runtime_url,
            icpe_auth_database_url=auth_url,
            icpe_jwt_active_kid=kid,
            icpe_jwt_private_key_pem=priv_pem,
            icpe_jwt_verification_keys=vkeys_json,
        )
    for password in ("runtime-pass-123", "auth-pass-12345"):
        assert password not in str(exc_info.value)
        assert password not in repr(exc_info.value)


def test_settings_repr_redacts_connection_secrets() -> None:
    settings = Settings(
        _env_file=None,
        database_url="postgresql+asyncpg://u:db-secret-pass-123@db:5432/icpe_dev",
        database_url_sync="postgresql+psycopg://u:sync-secret-pass-123@db:5432/icpe_dev",
        icpe_auth_database_url="postgresql+asyncpg://u2:auth-secret-pass-123@db:5432/icpe_dev",
        redis_url="redis://:redis-secret-pass-123@redis:6379/0",
    )
    dumped = repr(settings)
    for secret in (
        "db-secret-pass-123",
        "sync-secret-pass-123",
        "auth-secret-pass-123",
        "redis-secret-pass-123",
    ):
        assert secret not in dumped


def test_production_config_rejects_missing_or_mismatched_ed25519_keys() -> None:
    fernet_key = Fernet.generate_key().decode("utf-8")
    kid, priv_pem, _ = _generate_ed25519_env("k1")
    _, _, mismatched_vkeys = _generate_ed25519_env("k1")
    auth_db_url = "postgresql+asyncpg://icpe_auth_login:strong-prod-pass-123@db:5432/icpe_prod"

    with pytest.raises(ValidationError, match="does not match"):
        Settings(
            _env_file=None,
            icpe_env="production",
            icpe_auth_mode="bearer_jwt",
            icpe_credential_encryption_key=fernet_key,
            icpe_auth_database_url=auth_db_url,
            icpe_jwt_active_kid=kid,
            icpe_jwt_private_key_pem=priv_pem,
            icpe_jwt_verification_keys=mismatched_vkeys,
        )

    with pytest.raises(ValidationError, match="ICPE_JWT_ACTIVE_KID") as exc_info:
        Settings(
            _env_file=None,
            icpe_env="production",
            icpe_auth_mode="bearer_jwt",
            icpe_credential_encryption_key=fernet_key,
            icpe_auth_database_url=auth_db_url,
            icpe_jwt_active_kid="",
            icpe_jwt_private_key_pem=priv_pem,
            icpe_jwt_verification_keys=mismatched_vkeys,
        )
    assert "PRIVATE KEY" not in str(exc_info.value)


def _make_valid_prod_kwargs() -> dict[str, object]:
    fernet_key = Fernet.generate_key().decode("utf-8")
    kid, priv_pem, vkeys_json = _generate_ed25519_env()
    return {
        "_env_file": None,
        "icpe_env": "production",
        "icpe_auth_mode": "bearer_jwt",
        "icpe_cors_origins": "https://app.example.com",
        "redis_url": "rediss://redis.internal:6380/0",
        "icpe_credential_encryption_key": fernet_key,
        "icpe_auth_database_url": (
            "postgresql+asyncpg://icpe_auth_login:strong-prod-pass-123@db:5432/icpe_prod"
        ),
        "database_url": (
            "postgresql+asyncpg://icpe_app_runtime:strong-runtime-pass-456@db:5432/icpe_prod"
        ),
        "icpe_jwt_active_kid": kid,
        "icpe_jwt_private_key_pem": priv_pem,
        "icpe_jwt_verification_keys": vkeys_json,
        "minio_endpoint": "minio.internal:9000",
        "minio_use_ssl": True,
        "minio_access_key": "prod-minio-access-key",
        "minio_secret_key": "prod-minio-secret-key-123",
    }


@pytest.mark.parametrize(
    "bad_cors",
    [
        "",
        "   ",
        "*",
        "https://*.example.com",
        "http://app.example.com",
        "https://app.example.com,http://other.example.com",
        "https://app.example.com/subpath",
        "https://app.example.com?q=1",
        "https://user@app.example.com",
        "https://user:pass@app.example.com",
        "https://@app.example.com",
    ],
)
def test_production_config_rejects_invalid_or_insecure_cors(bad_cors: str) -> None:
    kwargs = _make_valid_prod_kwargs()
    kwargs["icpe_cors_origins"] = bad_cors
    with pytest.raises(ValidationError, match="ICPE_CORS_ORIGINS"):
        Settings(**kwargs)  # type: ignore[arg-type]


def test_production_config_accepts_explicit_https_cors_origins() -> None:
    kwargs = _make_valid_prod_kwargs()
    kwargs["icpe_cors_origins"] = "https://app.example.com, https://admin.example.com:8443"
    s = Settings(**kwargs)  # type: ignore[arg-type]
    assert s.cors_origins_list == [
        "https://app.example.com",
        "https://admin.example.com:8443",
    ]


@pytest.mark.parametrize(
    "bad_redis",
    [
        "",
        "redis://localhost:6380/0",
        "redis://127.0.0.1:6379/0",
        "redis://10.0.0.15:6379/0",
        "redis://redis.internal:6380/0",
        "http://redis.internal:6380",
        "rediss://",
        "rediss://redis.internal:/0",
        "rediss://redis.internal:0/0",
        "rediss://redis.internal:-1/0",
        "rediss://redis.internal:65536/0",
        "rediss://redis.internal:abc/0",
    ],
)
def test_production_config_rejects_plaintext_or_invalid_redis_url(bad_redis: str) -> None:
    kwargs = _make_valid_prod_kwargs()
    kwargs["redis_url"] = bad_redis
    with pytest.raises(ValidationError, match="REDIS_URL"):
        Settings(**kwargs)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "valid_redis",
    [
        "rediss://redis.internal/0",
        "rediss://redis.internal:6380/0",
        "rediss://:prod-redis-pass@redis.internal:6380/0",
    ],
)
def test_production_config_accepts_valid_rediss_url(valid_redis: str) -> None:
    kwargs = _make_valid_prod_kwargs()
    kwargs["redis_url"] = valid_redis
    s = Settings(**kwargs)  # type: ignore[arg-type]
    assert s.redis_url == valid_redis


def test_dev_and_test_preserve_plaintext_redis_and_local_cors_defaults() -> None:
    dev_settings = Settings(
        _env_file=None,
        icpe_env="development",
        icpe_cors_origins="",
        redis_url="redis://localhost:6380/0",
    )
    assert dev_settings.redis_url == "redis://localhost:6380/0"

    test_settings = Settings(
        _env_file=None,
        icpe_env="test",
        icpe_cors_origins="http://localhost:3000",
        redis_url="redis://localhost:6380/0",
    )
    assert test_settings.cors_origins_list == ["http://localhost:3000"]


# ---------------------------------------------------------------------------
# PostgreSQL 17 Auth DB Pool & icpe_auth_login Role Isolation (Tracks A & B)
# ---------------------------------------------------------------------------

_BACKEND_DIR = Path(__file__).resolve().parents[1]


@asynccontextmanager
async def _isolated_0004_auth_login_env(
    base_test_url: str,
) -> AsyncIterator[tuple[str, str, str]]:
    """Provision an isolated 0004-migrated PG17 DB + ephemeral `icpe_auth_login` principal."""
    parsed = make_url(validate_test_database_url(base_test_url))
    base_db = parsed.database or "icpe_test"
    suffix = uuid.uuid4().hex[:8]
    isolated_db = f"{base_db}_auth02iso_{suffix}_test"
    login_role = f"icpe_auth_login_{suffix}"
    login_pw = f"AuthLogin_{uuid.uuid4().hex}!"

    admin_sync_url = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
    mig_async_url = parsed.set(database=isolated_db).render_as_string(hide_password=False)
    mig_sync_url = derive_sync_database_url(mig_async_url)
    auth_async_url = parsed.set(
        database=isolated_db, username=login_role, password=login_pw
    ).render_as_string(hide_password=False)
    auth_native_dsn = auth_async_url.replace("postgresql+asyncpg://", "postgresql://", 1)

    def _setup() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")
            conn.execute(f"CREATE DATABASE {isolated_db}")

        prev_url = os.environ.get("DATABASE_URL")
        prev_sync = os.environ.get("DATABASE_URL_SYNC")
        try:
            os.environ["DATABASE_URL"] = mig_async_url
            os.environ["DATABASE_URL_SYNC"] = mig_sync_url
            get_settings.cache_clear()
            cfg = Config(str(_BACKEND_DIR / "alembic.ini"))
            cfg.set_main_option("script_location", str(_BACKEND_DIR / "alembic"))
            command.upgrade(cfg, "head")
        finally:
            if prev_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = prev_url
            if prev_sync is None:
                os.environ.pop("DATABASE_URL_SYNC", None)
            else:
                os.environ["DATABASE_URL_SYNC"] = prev_sync
            get_settings.cache_clear()

        mig_raw_sync = mig_sync_url.replace("postgresql+psycopg://", "postgresql://")
        with psycopg.connect(mig_raw_sync) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    f"""
                    CREATE ROLE {login_role}
                        LOGIN PASSWORD '{login_pw}'
                        NOSUPERUSER NOCREATEDB NOCREATEROLE NOBYPASSRLS INHERIT;
                    GRANT CONNECT ON DATABASE {isolated_db} TO {login_role};
                    GRANT icpe_auth_lookup TO {login_role}
                        WITH INHERIT TRUE, SET FALSE, ADMIN FALSE;
                    INSERT INTO tenants (id, name, status)
                    VALUES ('ten_alpha', 'Tenant Alpha', 'active'),
                           ('ten_beta', 'Tenant Beta', 'active');
                    INSERT INTO users (
                        id, email, display_name, status, is_platform_admin,
                        must_change_password, token_version, failed_login_attempts
                    )
                    VALUES (
                        'usr_alpha', 'alpha@example.com', 'Alpha', 'active',
                        FALSE, FALSE, 1, 0
                    );
                    INSERT INTO tenant_memberships (
                        id, user_id, tenant_id, role, status, is_default
                    )
                    VALUES ('mem_alpha', 'usr_alpha', 'ten_alpha', 'owner', 'active', TRUE);
                    """
                )
            conn.commit()

    def _teardown() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")
            conn.execute(f"DROP ROLE IF EXISTS {login_role}")

    await asyncio.to_thread(_setup)
    try:
        yield login_role, auth_async_url, auth_native_dsn
    finally:
        await asyncio.to_thread(_teardown)


@pytest.mark.asyncio
async def test_sqlalchemy_auth_pool_isolation_rls_and_guc_cleanup(
    test_db_url: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Track A: verify application SQLAlchemy AsyncEngine (`get_auth_db()`) behavior only."""
    async with _isolated_0004_auth_login_env(test_db_url) as (_login_role, auth_url, _native_dsn):
        await dispose_engine()
        monkeypatch.setenv("ICPE_AUTH_DATABASE_URL", auth_url)
        monkeypatch.setenv("ICPE_AUTH_DB_POOL_SIZE", "1")
        monkeypatch.setenv("ICPE_AUTH_DB_MAX_OVERFLOW", "0")
        monkeypatch.setenv("ICPE_AUTH_DB_POOL_TIMEOUT", "0.2")
        get_settings.cache_clear()

        try:
            auth_engine = get_auth_engine()
            app_engine = get_engine()
            assert auth_engine is not app_engine

            # Checkout 1: bind user GUC, verify scoped tenant visibility, deny SET ROLE & domains.
            gen1 = cast(AsyncGenerator[AsyncSession], get_auth_db())
            s1 = await anext(gen1)
            try:
                assert (await s1.execute(text("SELECT count(*) FROM tenants"))).scalar_one() == 0

                with pytest.raises(DBAPIError) as role_exc:
                    await s1.execute(text("SET ROLE icpe_auth_lookup"))
                assert getattr(role_exc.value.orig, "sqlstate", None) == "42501"
                await s1.rollback()

                await s1.execute(
                    text("SELECT set_config('app.current_user_id', 'usr_alpha', true)")
                )
                visible = (
                    (await s1.execute(text("SELECT id FROM tenants ORDER BY id"))).scalars().all()
                )
                assert visible == ["ten_alpha"]

                for restricted_sql in (
                    "SELECT count(*) FROM sites",
                    "SELECT count(*) FROM site_integrations",
                    "SELECT count(*) FROM ai_providers",
                    "SELECT count(*) FROM keywords",
                    "SELECT count(*) FROM content_pages",
                    "SELECT count(*) FROM ai_capabilities",
                    "DELETE FROM tenants WHERE id = 'ten_alpha'",
                ):
                    with pytest.raises(DBAPIError) as dom_exc:
                        await s1.execute(text(restricted_sql))
                    assert getattr(dom_exc.value.orig, "sqlstate", None) == "42501"
                    await s1.rollback()

                # Open an active transaction on s1 to hold the single pool connection.
                await s1.execute(
                    text("SELECT set_config('app.current_user_id', 'usr_alpha', true)")
                )
                gen_blocked = cast(AsyncGenerator[AsyncSession], get_auth_db())
                s_blocked = await anext(gen_blocked)
                try:
                    with pytest.raises(SQLAlchemyTimeoutError):
                        await s_blocked.execute(text("SELECT 1"))
                finally:
                    await gen_blocked.aclose()
            finally:
                await gen1.aclose()

            # Checkout 2 on same 1-connection pool: verify transaction-local GUCs reset to empty.
            gen2 = cast(AsyncGenerator[AsyncSession], get_auth_db())
            s2 = await anext(gen2)
            try:
                guc_user = (
                    await s2.execute(text("SELECT current_setting('app.current_user_id', true)"))
                ).scalar_one()
                assert not guc_user
                assert (await s2.execute(text("SELECT count(*) FROM tenants"))).scalar_one() == 0
            finally:
                await gen2.aclose()
        finally:
            await dispose_engine()
            get_settings.cache_clear()


@pytest.mark.asyncio
async def test_native_asyncpg_pool_icpe_auth_login_privileges_and_rls(
    test_db_url: str,
) -> None:
    """Track B: verify direct native `asyncpg` pool (`min_size/max_size`) below SQLAlchemy."""
    async with _isolated_0004_auth_login_env(test_db_url) as (login_role, _auth_url, native_dsn):
        pool = await asyncpg.create_pool(
            dsn=native_dsn,
            min_size=1,
            max_size=1,
            timeout=3.0,
            command_timeout=5.0,
            server_settings={
                "lock_timeout": "200ms",
                "statement_timeout": "300ms",
            },
        )
        try:
            async with pool.acquire() as conn:
                lookup_login = await conn.fetchval(
                    "SELECT rolcanlogin FROM pg_roles WHERE rolname = 'icpe_auth_lookup'"
                )
                assert lookup_login is False

                login_attrs = await conn.fetchrow(
                    "SELECT rolcanlogin, rolinherit, rolbypassrls FROM pg_roles WHERE rolname = $1",
                    login_role,
                )
                assert login_attrs is not None
                assert login_attrs["rolcanlogin"] is True
                assert login_attrs["rolinherit"] is True
                assert login_attrs["rolbypassrls"] is False

                member_row = await conn.fetchrow(
                    """
                    SELECT m.inherit_option, m.set_option, m.admin_option
                    FROM pg_auth_members m
                    JOIN pg_roles r ON r.oid = m.roleid
                    JOIN pg_roles u ON u.oid = m.member
                    WHERE r.rolname = 'icpe_auth_lookup' AND u.rolname = $1
                    """,
                    login_role,
                )
                assert member_row is not None
                assert member_row["inherit_option"] is True
                assert member_row["set_option"] is False
                assert member_row["admin_option"] is False

                has_usage = await conn.fetchval(
                    "SELECT pg_has_role(current_user, 'icpe_auth_lookup', 'USAGE')"
                )
                assert has_usage is True

                with pytest.raises(asyncpg.InsufficientPrivilegeError):
                    await conn.execute("SET ROLE icpe_auth_lookup")

                # Allowed auth operations work via inherited privileges; RLS filters tenants.
                user_email = await conn.fetchval("SELECT email FROM users WHERE id = 'usr_alpha'")
                assert user_email == "alpha@example.com"
                assert await conn.fetchval("SELECT count(*) FROM tenants") == 0

                async with conn.transaction():
                    await conn.execute(
                        "SELECT set_config('app.current_tenant_id', 'ten_beta', true)"
                    )
                    rows = await conn.fetch("SELECT id FROM tenants ORDER BY id")
                    assert [r["id"] for r in rows] == ["ten_beta"]

                    await conn.execute(
                        """
                        INSERT INTO auth_security_events (id, event_type, tenant_id, details_json)
                        VALUES ('asev_test_1', 'auth.test.event', 'ten_beta', '{}'::jsonb)
                        """
                    )

                for restricted in (
                    "SELECT count(*) FROM sites",
                    "SELECT count(*) FROM site_integrations",
                    "SELECT count(*) FROM ai_providers",
                    "SELECT count(*) FROM keywords",
                    "SELECT count(*) FROM content_pages",
                    "SELECT count(*) FROM ai_capabilities",
                    "UPDATE auth_security_events SET event_type = 'tamper'",
                    "DELETE FROM auth_security_events WHERE id = 'asev_test_1'",
                    "DELETE FROM tenants WHERE id = 'ten_beta'",
                ):
                    with pytest.raises(asyncpg.InsufficientPrivilegeError):
                        await conn.execute(restricted)

            # Second acquisition on single-connection native pool confirms GUC reset.
            async with pool.acquire() as conn2:
                guc_tenant = await conn2.fetchval(
                    "SELECT current_setting('app.current_tenant_id', true)"
                )
                assert not guc_tenant
                assert await conn2.fetchval("SELECT count(*) FROM tenants") == 0

                # Statement timeout enforcement under native asyncpg server_settings.
                with pytest.raises(asyncpg.QueryCanceledError):
                    await conn2.execute("SELECT pg_sleep(1.0)")
        finally:
            await pool.close()

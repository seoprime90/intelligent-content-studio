"""Tests for isolated test DB guards, env isolation, and fail-closed production settings."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from cryptography.fernet import Fernet
from pydantic import ValidationError

from icpe.api.deps import get_vault
from icpe.config import DEFAULT_DEV_JWT_SECRET, Settings, get_settings, validate_test_database_url
from icpe.main import create_app
from icpe.security.secrets import CredentialVault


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
    with pytest.raises(ValidationError, match="bearer_jwt"):
        Settings(
            _env_file=None,
            icpe_env="production",
            icpe_auth_mode="dev_header",
            icpe_jwt_secret="prod-secret-value-at-least-32-bytes-long",
            icpe_credential_encryption_key=fernet_key,
        )


@pytest.mark.parametrize(
    "weak_secret",
    [
        "",
        "too-short-secret",
        DEFAULT_DEV_JWT_SECRET,
        "change-me-in-production-min-32-chars",
        "dev-prefix-secret-that-looks-like-dev-only-key",
    ],
)
def test_production_config_rejects_weak_or_default_jwt_secrets(weak_secret: str) -> None:
    fernet_key = Fernet.generate_key().decode("utf-8")
    with pytest.raises(ValidationError, match="ICPE_JWT_SECRET") as exc_info:
        Settings(
            _env_file=None,
            icpe_env="production",
            icpe_auth_mode="bearer_jwt",
            icpe_jwt_secret=weak_secret,
            icpe_credential_encryption_key=fernet_key,
        )
    if weak_secret:
        assert weak_secret not in str(exc_info.value)


@pytest.mark.parametrize("bad_key", ["", "not-a-valid-fernet-key", "c2hvcnQ="])
def test_production_config_rejects_missing_or_invalid_encryption_key(bad_key: str) -> None:
    with pytest.raises(ValidationError, match="ICPE_CREDENTIAL_ENCRYPTION_KEY") as exc_info:
        Settings(
            _env_file=None,
            icpe_env="production",
            icpe_auth_mode="bearer_jwt",
            icpe_jwt_secret="prod-strong-jwt-signing-secret-over-32-chars",
            icpe_credential_encryption_key=bad_key,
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
    settings = Settings(
        _env_file=None,
        icpe_env="production",
        icpe_auth_mode="bearer_jwt",
        icpe_jwt_secret="prod-verified-jwt-secret-minimum-32-chars",
        icpe_credential_encryption_key=fernet_key,
    )
    vault = get_vault(settings)
    assert vault.is_ephemeral is False

    token = vault.encrypt_dict({"api_key": "value"})
    assert vault.decrypt_dict(token) == {"api_key": "value"}

    monkeypatch.setenv("ICPE_ENV", "production")
    monkeypatch.setenv("ICPE_AUTH_MODE", "bearer_jwt")
    monkeypatch.setenv("ICPE_JWT_SECRET", "prod-verified-jwt-secret-minimum-32-chars")
    monkeypatch.setenv("ICPE_CREDENTIAL_ENCRYPTION_KEY", fernet_key)
    get_settings.cache_clear()
    try:
        app = create_app()
        assert app.title == "ICPE SEO Intelligence API"
    finally:
        monkeypatch.setenv("ICPE_ENV", "test")
        monkeypatch.setenv("ICPE_AUTH_MODE", "dev_header")
        monkeypatch.delenv("ICPE_CREDENTIAL_ENCRYPTION_KEY", raising=False)
        get_settings.cache_clear()


def test_credential_vault_disallow_ephemeral_raises() -> None:
    with pytest.raises(ValueError, match="ICPE_CREDENTIAL_ENCRYPTION_KEY"):
        CredentialVault(key="", fallback_seed="any-seed", allow_ephemeral=False)

    with pytest.raises(ValueError, match="Invalid credential encryption key"):
        CredentialVault(key="bad-key-value", allow_ephemeral=True)


def test_dev_defaults_still_work_without_production_secrets() -> None:
    dev_settings = Settings(_env_file=None, icpe_env="development")
    assert dev_settings.icpe_auth_mode == "dev_header"
    assert get_vault(dev_settings).is_ephemeral is True

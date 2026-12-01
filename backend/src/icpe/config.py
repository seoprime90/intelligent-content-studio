"""Application settings loaded strictly from environment variables."""

import os
from functools import lru_cache
from typing import Literal, Self

from cryptography.fernet import Fernet
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError

DEFAULT_DEV_JWT_SECRET = "dev-only-insecure-secret-change-me-32chars"
_KNOWN_PLACEHOLDER_SECRETS = frozenset(
    {
        "",
        DEFAULT_DEV_JWT_SECRET,
        "change-me-in-production-min-32-chars",
        "dev-jwt-secret",
        "secret",
        "changeme",
    }
)
_UNSAFE_TEST_DB_MARKERS = ("dev", "prod", "staging", "stage")


def validate_test_database_url(raw_url: str | None) -> str:
    """Validate that destructive test fixtures target an isolated *_test PostgreSQL database."""
    if raw_url is None or not raw_url.strip():
        raise ValueError(
            "ICPE_TEST_DATABASE_URL must be explicitly set to an isolated PostgreSQL test "
            "database URL (for example ending in '_test'); generic DATABASE_URL is never used "
            "for destructive test fixtures."
        )

    candidate = raw_url.strip()
    try:
        parsed = make_url(candidate)
    except ArgumentError as exc:
        raise ValueError("ICPE_TEST_DATABASE_URL is not a valid SQLAlchemy database URL.") from exc

    if not parsed.drivername.startswith("postgresql"):
        raise ValueError(
            f"ICPE_TEST_DATABASE_URL must use a PostgreSQL driver, got '{parsed.drivername}'."
        )

    db_name = (parsed.database or "").strip()
    if not db_name:
        raise ValueError("ICPE_TEST_DATABASE_URL must include an explicit database name.")

    db_lower = db_name.lower()
    if any(marker in db_lower for marker in _UNSAFE_TEST_DB_MARKERS) or not db_lower.endswith(
        "_test"
    ):
        raise ValueError(
            f"Refusing destructive test run against unsafe database '{db_name}'. "
            "ICPE_TEST_DATABASE_URL database name must end with '_test' and must not contain "
            "'dev', 'prod', 'staging', or 'stage'."
        )

    return candidate


def derive_sync_database_url(async_url: str) -> str:
    """Convert an asyncpg PostgreSQL URL into a psycopg sync URL."""
    parsed = make_url(async_url)
    if parsed.drivername == "postgresql+asyncpg" or parsed.drivername == "postgresql":
        parsed = parsed.set(drivername="postgresql+psycopg")
    return parsed.render_as_string(hide_password=False)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    icpe_env: Literal["development", "test", "staging", "production"] = "development"
    icpe_api_host: str = "0.0.0.0"
    icpe_api_port: int = 8000
    icpe_cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Security & multi-tenant auth
    icpe_auth_mode: Literal["dev_header", "bearer_jwt"] = "dev_header"
    icpe_default_tenant_id: str = "tenant-demo-001"
    icpe_jwt_secret: str = Field(default=DEFAULT_DEV_JWT_SECRET, repr=False)
    icpe_jwt_algorithm: str = "HS256"
    icpe_credential_encryption_key: str = Field(default="", repr=False)

    # PostgreSQL & Redis
    database_url: str = "postgresql+asyncpg://icpe:icpe_dev_password@localhost:5433/icpe_dev"
    database_url_sync: str = "postgresql+psycopg://icpe:icpe_dev_password@localhost:5433/icpe_dev"
    redis_url: str = "redis://localhost:6380/0"

    # Optional external 9Router model gateway
    nine_router_base_url: str = ""
    nine_router_api_key: str = Field(default="", repr=False)
    nine_router_default_model: str = "gpt-4o-mini"

    # Optional external TypeSafe / Jev Decision Intelligence API
    jev_base_url: str = "https://api.typesafe.ai/v1"
    jev_api_key: str = Field(default="", repr=False)
    jev_default_model: str = "jev-latest"

    # Optional direct vendor APIs
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = Field(default="", repr=False)
    anthropic_api_key: str = Field(default="", repr=False)
    google_ai_api_key: str = Field(default="", repr=False)

    # HTTP integration timeouts
    integration_timeout_seconds: float = 20.0

    @model_validator(mode="after")
    def validate_production_security(self) -> Self:
        if self.icpe_env != "production":
            return self

        errors: list[str] = []

        if self.icpe_auth_mode != "bearer_jwt":
            errors.append("ICPE_AUTH_MODE must be 'bearer_jwt' when ICPE_ENV=production.")

        jwt_secret = self.icpe_jwt_secret.strip()
        if (
            jwt_secret in _KNOWN_PLACEHOLDER_SECRETS
            or len(jwt_secret) < 32
            or jwt_secret.lower().startswith("dev-")
            or "change-me" in jwt_secret.lower()
        ):
            errors.append(
                "ICPE_JWT_SECRET must be a non-default secret of at least 32 characters "
                "when ICPE_ENV=production."
            )

        enc_key = self.icpe_credential_encryption_key.strip()
        if not enc_key:
            errors.append(
                "ICPE_CREDENTIAL_ENCRYPTION_KEY must be explicitly set when ICPE_ENV=production."
            )
        else:
            try:
                Fernet(enc_key.encode("utf-8"))
            except (ValueError, TypeError):
                errors.append(
                    "ICPE_CREDENTIAL_ENCRYPTION_KEY must be a valid 32-byte URL-safe base64 "
                    "Fernet key when ICPE_ENV=production."
                )

        if errors:
            raise ValueError("Invalid production configuration: " + " ".join(errors))
        return self

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.icpe_cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    if os.environ.get("ICPE_ENV", "").strip().lower() == "test":
        return Settings(_env_file=None)
    return Settings()

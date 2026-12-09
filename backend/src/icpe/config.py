"""Application settings loaded strictly from environment variables."""

import json
import os
from functools import lru_cache
from typing import Literal, Self
from urllib.parse import urlsplit

from cryptography.fernet import Fernet
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    PublicFormat,
    load_pem_private_key,
    load_pem_public_key,
)
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

_KNOWN_PLACEHOLDER_SECRETS = frozenset(
    {
        "",
        "change-me-in-production-min-32-chars",
        "secret",
        "changeme",
        "icpe_dev_password",
        "icpe_minio_dev",
        "icpe_minio_dev_secret",
        "minioadmin",
    }
)
_UNSAFE_TEST_DB_MARKERS = ("dev", "prod", "staging", "stage")


def _validate_production_pg_url(
    raw_url: str, *, env_var_name: str, errors: list[str]
) -> URL | None:
    value = raw_url.strip()
    if not value:
        errors.append(f"{env_var_name} must be explicitly set when ICPE_ENV=production.")
        return None
    try:
        parsed = make_url(value)
    except ArgumentError:
        errors.append(f"{env_var_name} must be a valid PostgreSQL URL.")
        return None
    if parsed.drivername != "postgresql+asyncpg":
        errors.append(f"{env_var_name} must use 'postgresql+asyncpg' in production.")
        return None
    if not (parsed.username or "").strip() or not (parsed.database or "").strip():
        errors.append(f"{env_var_name} must specify username and database in production.")
        return None
    if any(key.lower() in {"user", "username", "password"} for key in parsed.query):
        errors.append(
            f"{env_var_name} must not override user or password via query parameters in production."
        )
        return None
    password = (parsed.password or "").strip()
    if (
        password in _KNOWN_PLACEHOLDER_SECRETS
        or "change-me" in password.lower()
        or len(password) < 12
    ):
        errors.append(f"{env_var_name} must include a non-placeholder password in production.")
        return None
    return parsed


def normalize_pem(raw: str) -> str:
    """Normalize escaped newlines in env-supplied PEM strings."""
    return raw.strip().replace("\\n", "\n")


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
    icpe_credential_encryption_key: str = Field(default="", repr=False)
    icpe_authz_cache_ttl_seconds: int = 30

    # Internal Auth (AUTH-02: Ed25519 + Argon2id + Cookie/CSRF + Auth DB)
    icpe_auth_database_url: str = Field(default="", repr=False)
    icpe_auth_db_pool_size: int = 5
    icpe_auth_db_max_overflow: int = 5
    icpe_auth_db_pool_timeout: float = 3.0
    icpe_auth_db_connect_timeout: float = 3.0
    icpe_auth_db_command_timeout: float = 5.0
    icpe_auth_db_lock_timeout_ms: int = 2000
    icpe_auth_db_statement_timeout_ms: int = 3000

    icpe_jwt_issuer: str = "icpe-auth"
    icpe_jwt_audience: str = "icpe-api"
    icpe_jwt_access_ttl_seconds: int = 900
    icpe_jwt_refresh_ttl_seconds: int = 604800
    icpe_jwt_refresh_absolute_ttl_seconds: int = 2592000
    icpe_jwt_refresh_grace_seconds: int = 5
    icpe_jwt_leeway_seconds: int = 10
    icpe_jwt_active_kid: str = ""
    icpe_jwt_private_key_pem: str = Field(default="", repr=False)
    icpe_jwt_verification_keys: str = ""

    icpe_argon2_memory_kib: int = 19456
    icpe_argon2_time_cost: int = 2
    icpe_argon2_parallelism: int = 1
    icpe_password_hash_max_concurrency: int = 4
    icpe_password_hash_queue_timeout_seconds: float = 2.0
    icpe_auth_rate_limit_lru_fallback: bool = True

    # PostgreSQL & Redis
    database_url: str = Field(
        default="postgresql+asyncpg://icpe:icpe_dev_password@localhost:5433/icpe_dev", repr=False
    )
    database_url_sync: str = Field(
        default="postgresql+psycopg://icpe:icpe_dev_password@localhost:5433/icpe_dev", repr=False
    )
    redis_url: str = Field(default="redis://localhost:6380/0", repr=False)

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

    # HTTP integration timeouts & optional controlled WordPress egress proxy
    integration_timeout_seconds: float = 20.0
    wp_egress_proxy_url: str = Field(default="", repr=False)

    # MinIO Object Storage & CP-05 Media Library Defaults
    minio_endpoint: str = "127.0.0.1:9000"
    minio_access_key: str = Field(default="icpe_minio_dev", repr=False)
    minio_secret_key: str = Field(default="icpe_minio_dev_secret", repr=False)
    minio_bucket: str = "icpe-media"
    minio_use_ssl: bool = False
    minio_region: str = "us-east-1"

    media_max_upload_bytes: int = 10 * 1024 * 1024
    media_max_image_pixels: int = 25_000_000
    media_presigned_url_ttl_seconds: int = 300
    media_soft_delete_retention_days: int = 7
    media_processing_max_concurrency: int = 4
    media_tenant_quota_bytes: int = 1_073_741_824  # 1 GiB approved V1 default
    media_tenant_quota_count: int = 500  # 500 active assets approved V1 default

    # CP-07 Multi-Step Content Workflows (disabled by default until PR3+ ready)
    cp07_workflows_enabled: bool = False

    @model_validator(mode="after")
    def validate_production_security(self) -> Self:
        if not (0 <= self.icpe_jwt_leeway_seconds <= 15):
            raise ValueError(
                "ICPE_JWT_LEEWAY_SECONDS must be between 0 and 15 seconds (ADR-005 cap)."
            )
        if not (0 <= self.icpe_authz_cache_ttl_seconds <= 30):
            raise ValueError(
                "ICPE_AUTHZ_CACHE_TTL_SECONDS must be between 0 and 30 seconds (ADR-005 cap)."
            )
        if self.icpe_auth_db_pool_size < 1 or self.icpe_auth_db_max_overflow < 0:
            raise ValueError("Invalid auth database pool configuration.")
        if self.icpe_auth_db_pool_timeout <= 0 or self.icpe_auth_db_connect_timeout <= 0:
            raise ValueError("Auth database timeouts must be positive.")
        if (
            self.icpe_auth_db_command_timeout <= 0
            or self.icpe_auth_db_lock_timeout_ms < 100
            or self.icpe_auth_db_statement_timeout_ms < 100
        ):
            raise ValueError("Auth database command/lock/statement timeouts are out of bounds.")
        if (
            self.icpe_argon2_memory_kib < 8192
            or self.icpe_argon2_time_cost < 1
            or self.icpe_argon2_parallelism < 1
            or self.icpe_password_hash_max_concurrency < 1
            or self.icpe_password_hash_queue_timeout_seconds <= 0
        ):
            raise ValueError("Invalid Argon2id or concurrency configuration.")
        if not (1 <= self.media_presigned_url_ttl_seconds <= 300):
            raise ValueError("MEDIA_PRESIGNED_URL_TTL_SECONDS must be between 1 and 300 seconds.")
        if not (1 <= self.media_max_upload_bytes <= 10 * 1024 * 1024):
            raise ValueError("MEDIA_MAX_UPLOAD_BYTES must be between 1 and 10485760 bytes.")
        if not (1 <= self.media_max_image_pixels <= 25_000_000):
            raise ValueError("MEDIA_MAX_IMAGE_PIXELS must be between 1 and 25000000 pixels.")
        if self.media_soft_delete_retention_days < 1 or self.media_processing_max_concurrency < 1:
            raise ValueError("Invalid media retention or processing concurrency configuration.")
        if self.media_tenant_quota_bytes < 1 or self.media_tenant_quota_count < 1:
            raise ValueError(
                "MEDIA_TENANT_QUOTA_BYTES and MEDIA_TENANT_QUOTA_COUNT must be strictly positive."
            )
        endpoint = self.minio_endpoint.strip()
        if (
            not endpoint
            or "://" in endpoint
            or "/" in endpoint
            or any(c.isspace() for c in endpoint)
        ):
            raise ValueError("MINIO_ENDPOINT must be a bare host[:port] without scheme or path.")
        if not self.minio_bucket.strip():
            raise ValueError("MINIO_BUCKET must be non-empty.")

        if self.icpe_env != "production":
            return self

        errors: list[str] = []

        if not self.minio_use_ssl:
            errors.append("MINIO_USE_SSL must be true when ICPE_ENV=production.")
        if endpoint.split(":", 1)[0].lower() in {"localhost", "127.0.0.1", "::1"}:
            errors.append("MINIO_ENDPOINT must not target loopback when ICPE_ENV=production.")
        if self.minio_access_key.strip() in _KNOWN_PLACEHOLDER_SECRETS:
            errors.append("MINIO_ACCESS_KEY must be a non-placeholder credential in production.")
        minio_secret = self.minio_secret_key.strip()
        if minio_secret in _KNOWN_PLACEHOLDER_SECRETS or len(minio_secret) < 12:
            errors.append(
                "MINIO_SECRET_KEY must be a non-placeholder credential (>=12 chars) in production."
            )

        if self.icpe_auth_mode != "bearer_jwt":
            errors.append("ICPE_AUTH_MODE must be 'bearer_jwt' when ICPE_ENV=production.")

        cors_origins = self.cors_origins_list
        if not cors_origins:
            errors.append(
                "ICPE_CORS_ORIGINS must specify at least one explicit https:// origin "
                "when ICPE_ENV=production."
            )
        else:
            for origin in cors_origins:
                if origin == "*" or "*" in origin:
                    errors.append(
                        "ICPE_CORS_ORIGINS must not contain wildcard '*' when ICPE_ENV=production."
                    )
                    continue
                try:
                    parsed_origin = urlsplit(origin)
                    _ = parsed_origin.port
                except ValueError:
                    errors.append(
                        "ICPE_CORS_ORIGINS entries must be valid https:// origins "
                        "when ICPE_ENV=production."
                    )
                    continue
                if (
                    parsed_origin.scheme.lower() != "https"
                    or not parsed_origin.netloc
                    or not parsed_origin.hostname
                    or parsed_origin.username is not None
                    or parsed_origin.password is not None
                    or "@" in parsed_origin.netloc
                    or parsed_origin.path
                    or parsed_origin.query
                    or parsed_origin.fragment
                ):
                    errors.append(
                        "ICPE_CORS_ORIGINS entries must be explicit https:// origins "
                        "without userinfo/path/query/fragment when ICPE_ENV=production."
                    )

        raw_redis = self.redis_url.strip()
        redis_valid = False
        try:
            parsed_redis = urlsplit(raw_redis)
            redis_port = parsed_redis.port
            redis_hostport = parsed_redis.netloc.rsplit("@", 1)[-1]
            has_empty_port = redis_hostport.endswith(":")
            redis_valid = (
                parsed_redis.scheme.lower() == "rediss"
                and bool(parsed_redis.hostname)
                and not has_empty_port
                and (redis_port is None or 1 <= redis_port <= 65535)
            )
        except ValueError:
            redis_valid = False
        if not redis_valid:
            errors.append(
                "REDIS_URL must use rediss:// (TLS) with a valid hostname and port "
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

        parsed_auth = _validate_production_pg_url(
            self.icpe_auth_database_url, env_var_name="ICPE_AUTH_DATABASE_URL", errors=errors
        )
        parsed_runtime = _validate_production_pg_url(
            self.database_url, env_var_name="DATABASE_URL", errors=errors
        )
        if parsed_auth is not None and parsed_runtime is not None:
            if self.database_url.strip() == self.icpe_auth_database_url.strip():
                errors.append(
                    "DATABASE_URL and ICPE_AUTH_DATABASE_URL must be distinct in production."
                )
            if (parsed_runtime.username or "").strip().lower() == (
                parsed_auth.username or ""
            ).strip().lower():
                errors.append(
                    "DATABASE_URL and ICPE_AUTH_DATABASE_URL must use distinct database usernames."
                )

        active_kid = self.icpe_jwt_active_kid.strip()
        priv_pem = normalize_pem(self.icpe_jwt_private_key_pem)
        raw_vkeys = self.icpe_jwt_verification_keys.strip()
        if not active_kid:
            errors.append("ICPE_JWT_ACTIVE_KID must be set when ICPE_ENV=production.")

        private_key: Ed25519PrivateKey | None = None
        if not priv_pem:
            errors.append("ICPE_JWT_PRIVATE_KEY_PEM must be set when ICPE_ENV=production.")
        else:
            try:
                loaded_priv = load_pem_private_key(priv_pem.encode("utf-8"), password=None)
                if not isinstance(loaded_priv, Ed25519PrivateKey):
                    errors.append("ICPE_JWT_PRIVATE_KEY_PEM must be an Ed25519 private key.")
                else:
                    private_key = loaded_priv
            except (ValueError, TypeError):
                errors.append("ICPE_JWT_PRIVATE_KEY_PEM could not be parsed as an Ed25519 key.")

        if not raw_vkeys:
            errors.append(
                "ICPE_JWT_VERIFICATION_KEYS must be set as a JSON map when ICPE_ENV=production."
            )
        else:
            try:
                parsed_vkeys = json.loads(raw_vkeys)
                if not isinstance(parsed_vkeys, dict) or not parsed_vkeys:
                    errors.append(
                        "ICPE_JWT_VERIFICATION_KEYS must be a non-empty JSON object of kid->PEM."
                    )
                else:
                    loaded_pubs: dict[str, Ed25519PublicKey] = {}
                    for kid, pem in parsed_vkeys.items():
                        if not isinstance(kid, str) or not kid.strip() or not isinstance(pem, str):
                            errors.append(
                                "ICPE_JWT_VERIFICATION_KEYS entries must map non-empty kid to PEM."
                            )
                            break
                        pub = load_pem_public_key(normalize_pem(pem).encode("utf-8"))
                        if not isinstance(pub, Ed25519PublicKey):
                            errors.append(
                                "ICPE_JWT_VERIFICATION_KEYS must contain only Ed25519 public keys."
                            )
                            break
                        loaded_pubs[kid.strip()] = pub
                    else:
                        if active_kid and active_kid not in loaded_pubs:
                            errors.append(
                                "ICPE_JWT_ACTIVE_KID must be present in ICPE_JWT_VERIFICATION_KEYS."
                            )
                        elif private_key is not None and active_kid in loaded_pubs:
                            expected_bytes = private_key.public_key().public_bytes(
                                Encoding.Raw, PublicFormat.Raw
                            )
                            actual_bytes = loaded_pubs[active_kid].public_bytes(
                                Encoding.Raw, PublicFormat.Raw
                            )
                            if expected_bytes != actual_bytes:
                                errors.append(
                                    "ICPE_JWT_PRIVATE_KEY_PEM does not match the active public key "
                                    "in ICPE_JWT_VERIFICATION_KEYS."
                                )
            except (json.JSONDecodeError, ValueError, TypeError):
                errors.append("ICPE_JWT_VERIFICATION_KEYS must contain valid Ed25519 public PEMs.")

        if errors:
            raise ValueError("Invalid production configuration: " + " ".join(errors))
        return self

    @property
    def effective_auth_database_url(self) -> str:
        explicit = self.icpe_auth_database_url.strip()
        if explicit:
            return explicit
        if self.icpe_env == "production":
            raise ValueError("ICPE_AUTH_DATABASE_URL is required in production.")
        return self.database_url

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.icpe_cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    if os.environ.get("ICPE_ENV", "").strip().lower() == "test":
        return Settings(_env_file=None)
    return Settings()

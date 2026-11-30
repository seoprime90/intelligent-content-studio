"""Application settings loaded strictly from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    icpe_env: Literal["development", "test", "staging", "production"] = "development"
    icpe_api_host: str = "0.0.0.0"
    icpe_api_port: int = 8000
    icpe_cors_origins: str = "http://localhost:3000,http://127.0.0.1:3000"

    # Security & multi-tenant auth
    icpe_auth_mode: Literal["dev_header", "bearer_jwt"] = "dev_header"
    icpe_default_tenant_id: str = "tenant-demo-001"
    icpe_jwt_secret: str = Field(default="dev-only-insecure-secret-change-me-32chars")
    icpe_jwt_algorithm: str = "HS256"
    icpe_credential_encryption_key: str = ""

    # PostgreSQL & Redis
    database_url: str = "postgresql+asyncpg://icpe:icpe_dev_password@localhost:5433/icpe_dev"
    database_url_sync: str = "postgresql+psycopg://icpe:icpe_dev_password@localhost:5433/icpe_dev"
    redis_url: str = "redis://localhost:6380/0"

    # Optional external 9Router model gateway
    nine_router_base_url: str = ""
    nine_router_api_key: str = ""
    nine_router_default_model: str = "gpt-4o-mini"

    # Optional external TypeSafe / Jev Decision Intelligence API
    jev_base_url: str = "https://api.typesafe.ai/v1"
    jev_api_key: str = ""
    jev_default_model: str = "jev-latest"

    # Optional direct vendor APIs
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: str = ""
    anthropic_api_key: str = ""
    google_ai_api_key: str = ""

    # HTTP integration timeouts
    integration_timeout_seconds: float = 20.0

    @property
    def cors_origins_list(self) -> list[str]:
        return [o.strip() for o in self.icpe_cors_origins.split(",") if o.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()

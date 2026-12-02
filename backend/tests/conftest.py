"""Pytest fixtures wired to the isolated PostgreSQL test database."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from icpe.config import derive_sync_database_url, get_settings, validate_test_database_url

# Enforce isolated test environment before importing app/DB helpers so local ../.env
# files and developer shell credentials never bleed into pytest runs.
os.environ["ICPE_ENV"] = "test"
for _isolated_env_var in (
    "DATABASE_URL",
    "DATABASE_URL_SYNC",
    "ICPE_AUTH_DATABASE_URL",
    "ICPE_JWT_ACTIVE_KID",
    "ICPE_JWT_PRIVATE_KEY_PEM",
    "ICPE_JWT_VERIFICATION_KEYS",
    "NINE_ROUTER_BASE_URL",
    "NINE_ROUTER_API_KEY",
    "JEV_API_KEY",
    "OPENAI_API_KEY",
    "ANTHROPIC_API_KEY",
    "GOOGLE_AI_API_KEY",
    "WP_TEST_SITE_URL",
    "WP_TEST_USERNAME",
    "WP_TEST_APP_PASSWORD",
    "GSC_SERVICE_ACCOUNT_JSON_PATH",
):
    os.environ.pop(_isolated_env_var, None)

if os.environ.get("ICPE_TEST_DATABASE_URL"):
    _initial_test_url = validate_test_database_url(os.environ.get("ICPE_TEST_DATABASE_URL"))
    os.environ["DATABASE_URL"] = _initial_test_url
    os.environ["DATABASE_URL_SYNC"] = derive_sync_database_url(_initial_test_url)

from icpe.db.base import Base  # noqa: E402
from icpe.db.session import get_auth_db, get_db  # noqa: E402
from icpe.main import create_app  # noqa: E402


@pytest.fixture(scope="session")
def test_db_url() -> str:
    validated_url = validate_test_database_url(os.environ.get("ICPE_TEST_DATABASE_URL"))
    os.environ["DATABASE_URL"] = validated_url
    os.environ["DATABASE_URL_SYNC"] = derive_sync_database_url(validated_url)
    get_settings.cache_clear()
    return validated_url


@pytest.fixture
async def db_engine(test_db_url: str) -> AsyncIterator[AsyncEngine]:
    safe_url = validate_test_database_url(test_db_url)
    engine = create_async_engine(safe_url, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    yield engine
    await engine.dispose()


@pytest.fixture
async def db_session(db_engine: AsyncEngine) -> AsyncIterator[AsyncSession]:
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        yield session


@pytest.fixture
async def api_client(db_engine: AsyncEngine) -> AsyncIterator[AsyncClient]:
    get_settings.cache_clear()
    app = create_app()
    factory = async_sessionmaker(bind=db_engine, expire_on_commit=False, autoflush=False)

    async def _override_db() -> AsyncIterator[AsyncSession]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_auth_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()

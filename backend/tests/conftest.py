"""Pytest fixtures wired to the isolated PostgreSQL test database."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

os.environ.setdefault(
    "DATABASE_URL", "postgresql+asyncpg://icpe:icpe_dev_password@localhost:5433/icpe_test"
)
os.environ.setdefault(
    "DATABASE_URL_SYNC", "postgresql+psycopg://icpe:icpe_dev_password@localhost:5433/icpe_test"
)

from icpe.config import get_settings
from icpe.db.base import Base
from icpe.db.session import get_db
from icpe.main import create_app


@pytest.fixture(scope="session")
def test_db_url() -> str:
    return os.environ.get(
        "DATABASE_URL",
        "postgresql+asyncpg://icpe:icpe_dev_password@localhost:5433/icpe_test",
    )


@pytest.fixture
async def db_session(test_db_url: str) -> AsyncIterator[AsyncSession]:
    engine = create_async_engine(test_db_url, future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    async with factory() as session:
        yield session

    await engine.dispose()


@pytest.fixture
async def api_client(db_session: AsyncSession) -> AsyncIterator[AsyncClient]:
    get_settings.cache_clear()
    app = create_app()

    async def _override_db() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as client:
        yield client
    app.dependency_overrides.clear()

"""Database engine, async session factory, and FastAPI dependency."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from sqlalchemy import event, text
from sqlalchemy.engine import Connection, make_url
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from icpe.config import get_settings

_engine: AsyncEngine | None = None
_session_factory: async_sessionmaker[AsyncSession] | None = None
_auth_engine: AsyncEngine | None = None
_auth_session_factory: async_sessionmaker[AsyncSession] | None = None


def bind_tenant_session(session: AsyncSession, tenant_id: str) -> None:
    """Set transaction-local tenant context for every transaction on this session."""
    cleaned = tenant_id.strip()
    if not cleaned:
        raise ValueError("Verified non-empty tenant_id is required.")
    if "icpe_tenant_listener" in session.info:
        _unbind_tenant_session(session)
    session.info["icpe_tenant_id"] = cleaned

    def set_tenant_context(
        sync_session: object, transaction: object, connection: Connection
    ) -> None:
        del sync_session, transaction
        connection.execute(
            text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": cleaned}
        )

    session.info["icpe_tenant_listener"] = set_tenant_context
    event.listen(session.sync_session, "after_begin", set_tenant_context)


def _unbind_tenant_session(session: AsyncSession, *_: object) -> None:
    listener = session.info.pop("icpe_tenant_listener", None)
    if listener is not None and event.contains(session.sync_session, "after_begin", listener):
        event.remove(session.sync_session, "after_begin", listener)
    session.info.pop("icpe_tenant_id", None)


@asynccontextmanager
async def tenant_session_scope(
    session: AsyncSession, tenant_id: str
) -> AsyncIterator[AsyncSession]:
    cleaned = tenant_id.strip()
    if not cleaned:
        raise ValueError("Verified non-empty tenant_id is required.")
    try:
        # Apply GUC before registering after_begin so a fresh session sends set_config once.
        await session.execute(
            text("SELECT set_config('app.current_tenant_id', :tid, true)"),
            {"tid": cleaned},
        )
        bind_tenant_session(session, cleaned)
        yield session
    finally:
        _unbind_tenant_session(session)


@asynccontextmanager
async def open_tenant_session(
    tenant_id: str,
    *,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
) -> AsyncIterator[AsyncSession]:
    cleaned = tenant_id.strip()
    if not cleaned:
        raise ValueError("Verified non-empty tenant_id is required.")
    factory = session_factory or get_session_factory()
    async with factory() as session:
        try:
            async with tenant_session_scope(session, cleaned):
                yield session
        finally:
            if session.in_transaction():
                await session.rollback()


def get_engine() -> AsyncEngine:
    global _engine
    if _engine is None:
        settings = get_settings()
        _engine = create_async_engine(
            settings.database_url,
            pool_pre_ping=True,
            future=True,
        )
    return _engine


def get_session_factory() -> async_sessionmaker[AsyncSession]:
    global _session_factory
    if _session_factory is None:
        _session_factory = async_sessionmaker(
            bind=get_engine(),
            expire_on_commit=False,
            autoflush=False,
        )
    return _session_factory


def get_auth_engine() -> AsyncEngine:
    """Return the dedicated SQLAlchemy AsyncEngine for internal auth endpoints.

    Uses `ICPE_AUTH_DATABASE_URL` (`icpe_auth_login` inherited privileges, never `SET ROLE`)
    with bounded pool size and PostgreSQL lock/statement timeouts. Kept strictly separate
    from `get_engine()` / `get_db()`.
    """
    global _auth_engine
    if _auth_engine is None:
        settings = get_settings()
        auth_url = settings.effective_auth_database_url
        parsed = make_url(auth_url)
        connect_args: dict[str, object] = {}
        if parsed.drivername == "postgresql+asyncpg":
            connect_args = {
                "timeout": settings.icpe_auth_db_connect_timeout,
                "command_timeout": settings.icpe_auth_db_command_timeout,
                "server_settings": {
                    "lock_timeout": f"{settings.icpe_auth_db_lock_timeout_ms}ms",
                    "statement_timeout": f"{settings.icpe_auth_db_statement_timeout_ms}ms",
                },
            }
        _auth_engine = create_async_engine(
            auth_url,
            pool_size=settings.icpe_auth_db_pool_size,
            max_overflow=settings.icpe_auth_db_max_overflow,
            pool_timeout=settings.icpe_auth_db_pool_timeout,
            pool_recycle=1800,
            pool_pre_ping=True,
            connect_args=connect_args,
            future=True,
        )
    return _auth_engine


def get_auth_session_factory() -> async_sessionmaker[AsyncSession]:
    global _auth_session_factory
    if _auth_session_factory is None:
        _auth_session_factory = async_sessionmaker(
            bind=get_auth_engine(),
            expire_on_commit=False,
            autoflush=False,
        )
    return _auth_session_factory


async def dispose_engine() -> None:
    global _engine, _session_factory, _auth_engine, _auth_session_factory
    if _engine is not None:
        await _engine.dispose()
        _engine = None
        _session_factory = None
    if _auth_engine is not None:
        await _auth_engine.dispose()
        _auth_engine = None
        _auth_session_factory = None


async def get_db() -> AsyncIterator[AsyncSession]:
    factory = get_session_factory()
    async with factory() as session:
        yield session


async def get_auth_db() -> AsyncIterator[AsyncSession]:
    factory = get_auth_session_factory()
    async with factory() as session:
        yield session

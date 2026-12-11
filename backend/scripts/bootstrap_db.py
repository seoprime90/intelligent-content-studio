"""Idempotent ICPE DB role, catalog, and MinIO bucket bootstrapper (production & staging).

Run under the PostgreSQL schema-owner/migrator role AFTER `alembic upgrade head`:
    uv run --no-sync python scripts/bootstrap_db.py --init-minio
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

import psycopg
from minio import Minio
from psycopg import sql
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

_SRC_DIR = Path(__file__).resolve().parents[1] / "src"
if str(_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(_SRC_DIR))

from icpe.ai.capabilities import CapabilityRegistry  # noqa: E402
from icpe.config import get_settings  # noqa: E402


def _require_env(*names: str) -> str:
    for name in names:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    raise RuntimeError(f"Required environment variable ({' or '.join(names)}) is missing or empty.")


def _provision_roles(
    *,
    sync_url: str,
    app_runtime_password: str,
    auth_login_password: str,
) -> None:
    """Ensure non-owner `icpe_app_runtime` and `icpe_auth_login` login roles exist."""
    libpq_url = sync_url.replace("postgresql+psycopg://", "postgresql://", 1)
    with psycopg.connect(libpq_url, autocommit=True) as conn, conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime'")
        if cur.fetchone() is None:
            raise RuntimeError("Role icpe_app_runtime not found; run `alembic upgrade head` first.")
        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'icpe_auth_lookup'")
        if cur.fetchone() is None:
            raise RuntimeError("Role icpe_auth_lookup not found; run `alembic upgrade head` first.")

        cur.execute(
            sql.SQL(
                "ALTER ROLE icpe_app_runtime WITH LOGIN NOSUPERUSER "
                "NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD {}"
            ).format(sql.Literal(app_runtime_password))
        )

        cur.execute("SELECT 1 FROM pg_roles WHERE rolname = 'icpe_auth_login'")
        if cur.fetchone() is None:
            cur.execute(
                sql.SQL(
                    "CREATE ROLE icpe_auth_login WITH LOGIN INHERIT NOSUPERUSER "
                    "NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD {}"
                ).format(sql.Literal(auth_login_password))
            )
        else:
            cur.execute(
                sql.SQL(
                    "ALTER ROLE icpe_auth_login WITH LOGIN INHERIT NOSUPERUSER "
                    "NOCREATEDB NOCREATEROLE NOBYPASSRLS PASSWORD {}"
                ).format(sql.Literal(auth_login_password))
            )
        cur.execute(
            "GRANT icpe_auth_lookup TO icpe_auth_login WITH INHERIT TRUE, SET FALSE, ADMIN FALSE"
        )


async def _seed_ai_capabilities(async_migrator_url: str) -> None:
    engine = create_async_engine(async_migrator_url, future=True)
    factory = async_sessionmaker(bind=engine, expire_on_commit=False, autoflush=False)
    try:
        async with factory() as session:
            await CapabilityRegistry().ensure_seeded(session)
            await session.commit()
    finally:
        await engine.dispose()


def _ensure_minio_bucket() -> None:
    settings = get_settings()
    client = Minio(
        settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        secure=settings.minio_use_ssl,
        region=settings.minio_region,
    )
    if not client.bucket_exists(settings.minio_bucket):
        client.make_bucket(settings.minio_bucket)


def main() -> None:
    parser = argparse.ArgumentParser(description="Bootstrap ICPE DB roles, catalog, and MinIO.")
    parser.add_argument(
        "--init-minio",
        action="store_true",
        help="Ensure MINIO_BUCKET exists in MinIO.",
    )
    args = parser.parse_args()

    async_migrator_url = _require_env("DATABASE_URL")
    sync_migrator_url = _require_env("DATABASE_URL_SYNC")
    app_runtime_password = _require_env("ICPE_APP_RUNTIME_PASSWORD", "STAGING_APP_RUNTIME_PASSWORD")
    auth_login_password = _require_env("ICPE_AUTH_LOGIN_PASSWORD", "STAGING_AUTH_LOGIN_PASSWORD")

    _provision_roles(
        sync_url=sync_migrator_url,
        app_runtime_password=app_runtime_password,
        auth_login_password=auth_login_password,
    )
    asyncio.run(_seed_ai_capabilities(async_migrator_url))
    if args.init_minio:
        _ensure_minio_bucket()
    print("ICPE DB roles and ai_capabilities catalog bootstrap complete.")


if __name__ == "__main__":
    main()

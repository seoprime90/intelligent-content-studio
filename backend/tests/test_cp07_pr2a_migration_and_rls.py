"""PostgreSQL 17 migration, FORCE RLS, GRANT, composite FK, and CHECK tests for CP07-PR2-A."""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

import psycopg
import pytest
from alembic import command
from alembic.config import Config
from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, ProgrammingError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from icpe.config import Settings, derive_sync_database_url, get_settings
from icpe.db import (
    Base,
    WorkflowApprovalRequest,
    WorkflowCheckpoint,
    WorkflowCheckpointWrite,
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowDispatch,
    WorkflowEvent,
    WorkflowRun,
    WorkflowStepRun,
)
from icpe.schemas.workflows import WorkflowApprovalRequestRead, WorkflowRunControlRequest

BACKEND_DIR = Path(__file__).resolve().parents[1]

_TENANT_RLS_TABLES: tuple[str, ...] = (
    "workflow_definitions",
    "workflow_definition_versions",
    "workflow_runs",
    "workflow_step_runs",
    "workflow_approval_requests",
    "workflow_events",
    "workflow_checkpoints",
    "workflow_checkpoint_writes",
)

_MCP_READ_TABLES: tuple[str, ...] = (
    "workflow_definitions",
    "workflow_definition_versions",
    "workflow_runs",
    "workflow_step_runs",
    "workflow_approval_requests",
    "workflow_events",
)

_MCP_DENIED_TABLES: tuple[str, ...] = (
    "workflow_dispatch",
    "workflow_checkpoints",
    "workflow_checkpoint_writes",
)


def _alembic_config() -> Config:
    cfg = Config(str(BACKEND_DIR / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
    return cfg


def _derived_test_db_urls(base_async_url: str, suffix: str) -> tuple[str, str, str, str]:
    parsed = make_url(base_async_url)
    base_db = parsed.database or "icpe_test"
    isolated_db = f"{base_db}_{suffix}_test"
    admin_sync_url = parsed.set(drivername="postgresql").render_as_string(hide_password=False)
    mig_async_url = parsed.set(database=isolated_db).render_as_string(hide_password=False)
    mig_sync_url = derive_sync_database_url(mig_async_url)
    return isolated_db, admin_sync_url, mig_async_url, mig_sync_url


def _run_alembic(mig_async_url: str, mig_sync_url: str, action: str, revision: str) -> None:
    prev_db_url = os.environ.get("DATABASE_URL")
    prev_sync_url = os.environ.get("DATABASE_URL_SYNC")
    try:
        os.environ["DATABASE_URL"] = mig_async_url
        os.environ["DATABASE_URL_SYNC"] = mig_sync_url
        get_settings.cache_clear()
        if action == "upgrade":
            command.upgrade(_alembic_config(), revision)
        else:
            command.downgrade(_alembic_config(), revision)
    finally:
        if prev_db_url is None:
            os.environ.pop("DATABASE_URL", None)
        else:
            os.environ["DATABASE_URL"] = prev_db_url
        if prev_sync_url is None:
            os.environ.pop("DATABASE_URL_SYNC", None)
        else:
            os.environ["DATABASE_URL_SYNC"] = prev_sync_url
        get_settings.cache_clear()


@asynccontextmanager
async def _isolated_cp07_db(
    base_async_url: str,
    suffix: str,
) -> AsyncIterator[tuple[str, str, str]]:
    isolated_db, admin_sync_url, mig_async_url, mig_sync_url = _derived_test_db_urls(
        base_async_url, suffix
    )

    def _create_and_migrate() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")
            conn.execute(f"CREATE DATABASE {isolated_db}")
            conn.execute(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                        CREATE ROLE icpe_app_runtime LOGIN PASSWORD 'runtime_test_pw' NOBYPASSRLS;
                    END IF;
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                        CREATE ROLE icpe_mcp_readonly LOGIN PASSWORD 'mcp_test_pw' NOBYPASSRLS;
                    END IF;
                END $$;
                """
            )

        _run_alembic(mig_async_url, mig_sync_url, "upgrade", "head")

    def _drop_db() -> None:
        with psycopg.connect(admin_sync_url, autocommit=True) as conn:
            conn.execute(f"DROP DATABASE IF EXISTS {isolated_db} WITH (FORCE)")

    await asyncio.to_thread(_create_and_migrate)
    try:
        yield isolated_db, mig_async_url, mig_sync_url
    finally:
        await asyncio.to_thread(_drop_db)


def test_workflow_orm_models_registered_and_config_default_false() -> None:
    expected_models = (
        WorkflowDefinition,
        WorkflowDefinitionVersion,
        WorkflowRun,
        WorkflowStepRun,
        WorkflowApprovalRequest,
        WorkflowEvent,
        WorkflowDispatch,
        WorkflowCheckpoint,
        WorkflowCheckpointWrite,
    )
    for model_cls in expected_models:
        assert model_cls.__tablename__ in Base.metadata.tables

    def_ver_table = Base.metadata.tables["workflow_definition_versions"]
    unique_cols = {
        tuple(c.name for c in constraint.columns)
        for constraint in def_ver_table.constraints
        if constraint.__class__.__name__ == "UniqueConstraint"
    }
    assert ("id", "tenant_id") in unique_cols

    settings = Settings(
        icpe_env="test",
        database_url="postgresql+asyncpg://icpe:icpe@localhost:5432/icpe_test",
        database_url_sync="postgresql+psycopg://icpe:icpe@localhost:5432/icpe_test",
    )
    assert settings.cp07_workflows_enabled is False


def test_workflow_pydantic_contracts_frozen_and_non_nullable_expiry() -> None:
    now = datetime.now(UTC)
    dto = WorkflowApprovalRequestRead(
        id="wfa_1",
        tenant_id="ten_a",
        run_id="wfr_1",
        step_key="wp_draft_gate",
        target_type="wp_draft_gate",
        target_id="proj_1",
        required_role="editor",
        status="pending",
        version=1,
        requested_at=now,
        expires_at=now + timedelta(hours=72),
        decided_by=None,
        decided_at=None,
        decision_reason=None,
    )
    with pytest.raises(ValidationError):
        dto.status = "approved"  # type: ignore[misc]

    with pytest.raises(ValidationError):
        WorkflowApprovalRequestRead(  # type: ignore[arg-type]
            id="wfa_2",
            tenant_id="ten_a",
            run_id="wfr_1",
            step_key="wp_draft_gate",
            target_type="wp_draft_gate",
            target_id="proj_1",
            required_role="editor",
            status="pending",
            version=1,
            requested_at=now,
            expires_at=None,
            decided_by=None,
            decided_at=None,
            decision_reason=None,
        )

    req = WorkflowRunControlRequest(expected_version=1, reason="pause")
    assert req.expected_version == 1


@pytest.mark.asyncio
async def test_postgres_0014_migration_rls_grants_fks_and_checks() -> None:
    test_db_url = os.environ.get("ICPE_TEST_DATABASE_URL")
    if not test_db_url:
        pytest.skip("ICPE_TEST_DATABASE_URL is not configured for PostgreSQL 0014 test")

    async with _isolated_cp07_db(test_db_url, "cp07_pr2a") as (_db, mig_async_url, mig_sync_url):
        await asyncio.to_thread(
            _run_alembic, mig_async_url, mig_sync_url, "downgrade", "0013_cp06_workspace_settings"
        )
        await asyncio.to_thread(_run_alembic, mig_async_url, mig_sync_url, "upgrade", "head")

        engine = create_async_engine(mig_async_url)
        session_maker = async_sessionmaker(engine, expire_on_commit=False)
        try:
            now = datetime.now(UTC)
            exp = now + timedelta(hours=72)

            async with session_maker() as session:
                for tbl in _TENANT_RLS_TABLES:
                    row = (
                        await session.execute(
                            text(
                                """
                                SELECT relrowsecurity, relforcerowsecurity
                                FROM pg_class
                                WHERE relnamespace = 'public'::regnamespace AND relname = :tbl
                                """
                            ),
                            {"tbl": tbl},
                        )
                    ).one()
                    assert row.relrowsecurity is True, f"{tbl} missing ENABLE RLS"
                    assert row.relforcerowsecurity is True, f"{tbl} missing FORCE RLS"

                dispatch_rls = (
                    await session.execute(
                        text(
                            """
                            SELECT relrowsecurity
                            FROM pg_class
                            WHERE relnamespace = 'public'::regnamespace
                              AND relname = 'workflow_dispatch'
                            """
                        )
                    )
                ).scalar_one()
                assert dispatch_rls is False

                jsonb_cols = (
                    await session.execute(
                        text(
                            """
                            SELECT table_name, column_name, data_type
                            FROM information_schema.columns
                            WHERE table_schema = 'public'
                              AND (
                                (table_name = 'workflow_definition_versions'
                                 AND column_name IN ('graph_json', 'config_json'))
                                OR (table_name = 'workflow_step_runs'
                                    AND column_name IN ('input_ref_json', 'output_ref_json'))
                                OR (table_name = 'workflow_events'
                                    AND column_name = 'details_json')
                              )
                            """
                        )
                    )
                ).all()
                assert len(jsonb_cols) == 5
                assert all(col.data_type == "jsonb" for col in jsonb_cols)

                seed_stmts = (
                    """
                    INSERT INTO tenants (id, name, status, created_at, updated_at)
                    VALUES ('ten_a', 'Tenant A', 'active', :now, :now),
                           ('ten_b', 'Tenant B', 'active', :now, :now)
                    """,
                    """
                    INSERT INTO sites (
                        id, tenant_id, name, domain, base_url,
                        cms_type, language, status, created_at, updated_at
                    )
                    VALUES (
                        'site_a', 'ten_a', 'Site A', 'a.example.com',
                        'https://a.example.com', 'wordpress', 'fa', 'active', :now, :now
                    ), (
                        'site_b', 'ten_b', 'Site B', 'b.example.com',
                        'https://b.example.com', 'wordpress', 'fa', 'active', :now, :now
                    )
                    """,
                    """
                    INSERT INTO content_projects (
                        id, tenant_id, site_id, title,
                        status, language, created_at, updated_at
                    )
                    VALUES ('proj_a', 'ten_a', 'site_a', 'Proj A', 'draft', 'fa', :now, :now),
                           ('proj_b', 'ten_b', 'site_b', 'Proj B', 'draft', 'fa', :now, :now)
                    """,
                    """
                    INSERT INTO workflow_definitions (
                        id, tenant_id, template_key, name,
                        current_version, enabled, created_at, updated_at
                    )
                    VALUES ('wfd_a', 'ten_a', 'content_v1', 'Content V1', 1, true, :now, :now),
                           ('wfd_b', 'ten_b', 'content_v1', 'Content V1', 1, true, :now, :now)
                    """,
                    """
                    INSERT INTO workflow_definition_versions (
                        id, tenant_id, definition_id, version,
                        graph_json, config_json, created_by, created_at
                    )
                    VALUES ('wfdv_a', 'ten_a', 'wfd_a', 1, '{}'::jsonb, '{}'::jsonb, 'sys', :now),
                           ('wfdv_b', 'ten_b', 'wfd_b', 1, '{}'::jsonb, '{}'::jsonb, 'sys', :now)
                    """,
                    """
                    INSERT INTO workflow_runs (
                        id, tenant_id, definition_version_id, project_id, site_id, status,
                        version, idempotency_key, fencing_token, attempt_count,
                        created_at, updated_at
                    )
                    VALUES
                        ('wfr_a1', 'ten_a', 'wfdv_a', 'proj_a', 'site_a', 'queued',
                         1, 'idem_a1', 0, 0, :now, :now),
                        ('wfr_a2', 'ten_a', 'wfdv_a', 'proj_a', 'site_a', 'queued',
                         1, 'idem_a2', 0, 0, :now, :now),
                        ('wfr_b1', 'ten_b', 'wfdv_b', 'proj_b', 'site_b', 'queued',
                         1, 'idem_b1', 0, 0, :now, :now)
                    """,
                    """
                    INSERT INTO workflow_step_runs (
                        id, tenant_id, run_id, step_key, attempt, status,
                        input_ref_json, output_ref_json, created_at, updated_at
                    )
                    VALUES
                        ('wfs_a1', 'ten_a', 'wfr_a1', 'brief', 1, 'pending',
                         '{}'::jsonb, '{}'::jsonb, :now, :now),
                        ('wfs_b1', 'ten_b', 'wfr_b1', 'brief', 1, 'pending',
                         '{}'::jsonb, '{}'::jsonb, :now, :now)
                    """,
                    """
                    INSERT INTO workflow_approval_requests (
                        id, tenant_id, run_id, step_key, target_type, target_id,
                        required_role, status, version, approval_context_hash,
                        requested_at, expires_at
                    )
                    VALUES
                        ('wfa_a1', 'ten_a', 'wfr_a1', 'brief', 'brief', 'brf_a1',
                         'editor', 'pending', 1, 'hash_a', :now, :exp),
                        ('wfa_b1', 'ten_b', 'wfr_b1', 'brief', 'brief', 'brf_b1',
                         'editor', 'pending', 1, 'hash_b', :now, :exp)
                    """,
                    """
                    INSERT INTO workflow_events (
                        id, tenant_id, run_id, step_key, event_type,
                        actor_type, actor_id, details_json, created_at
                    )
                    VALUES
                        ('wfe_a1', 'ten_a', 'wfr_a1', NULL, 'run.created',
                         'user', 'u_a', '{}'::jsonb, :now),
                        ('wfe_b1', 'ten_b', 'wfr_b1', NULL, 'run.created',
                         'user', 'u_b', '{}'::jsonb, :now)
                    """,
                    """
                    INSERT INTO workflow_dispatch (run_id, tenant_id, status, available_at)
                    VALUES ('wfr_a1', 'ten_a', 'queued', :now),
                           ('wfr_b1', 'ten_b', 'queued', :now)
                    """,
                    """
                    INSERT INTO workflow_checkpoints (
                        tenant_id, run_id, thread_id, checkpoint_ns, checkpoint_id,
                        parent_checkpoint_id, type, checkpoint_blob,
                        metadata_type, metadata_blob, created_at
                    )
                    VALUES
                        ('ten_a', 'wfr_a1', 'ten_a:wfr_a1', '', 'ck_1',
                         NULL, 'msgpack', :blob, 'msgpack', :blob, :now),
                        ('ten_b', 'wfr_b1', 'ten_b:wfr_b1', '', 'ck_1',
                         NULL, 'msgpack', :blob, 'msgpack', :blob, :now)
                    """,
                    """
                    INSERT INTO workflow_checkpoint_writes (
                        tenant_id, run_id, thread_id, checkpoint_ns, checkpoint_id,
                        task_id, idx, channel, type, value_blob
                    )
                    VALUES
                        ('ten_a', 'wfr_a1', 'ten_a:wfr_a1', '', 'ck_1',
                         't_1', 0, 'ch', 'msgpack', :blob),
                        ('ten_b', 'wfr_b1', 'ten_b:wfr_b1', '', 'ck_1',
                         't_1', 0, 'ch', 'msgpack', :blob)
                    """,
                )
                for stmt in seed_stmts:
                    await session.execute(text(stmt), {"now": now, "exp": exp, "blob": b"\x80"})
                await session.commit()

            async with session_maker() as session:
                ck = (
                    await session.execute(
                        text(
                            "SELECT type, checkpoint_blob, metadata_type, metadata_blob "
                            "FROM workflow_checkpoints "
                            "WHERE tenant_id = 'ten_a' AND run_id = 'wfr_a1'"
                        )
                    )
                ).one()
                assert ck.type == "msgpack"
                assert ck.metadata_type == "msgpack"
                assert bytes(ck.checkpoint_blob) == b"\x80"

            async with session_maker() as session:
                await session.execute(text("SET LOCAL ROLE icpe_app_runtime"))
                for tbl in _TENANT_RLS_TABLES:
                    cnt = (await session.execute(text(f"SELECT count(*) FROM {tbl}"))).scalar_one()
                    assert cnt == 0, f"{tbl} leaked rows without tenant context"
                with pytest.raises(ProgrammingError):
                    await session.execute(
                        text(
                            "INSERT INTO workflow_definitions ("
                            "id, tenant_id, template_key, name, current_version, "
                            "enabled, created_at, updated_at"
                            ") VALUES ('wfd_x', 'ten_a', 'k', 'n', 1, true, :now, :now)"
                        ),
                        {"now": now},
                    )
                await session.rollback()

            async with session_maker() as session:
                await session.execute(text("SET LOCAL ROLE icpe_app_runtime"))
                await session.execute(
                    text("SELECT set_config('app.current_tenant_id', 'ten_a', true)")
                )
                for tbl in _TENANT_RLS_TABLES:
                    foreign_cnt = (
                        await session.execute(
                            text(f"SELECT count(*) FROM {tbl} WHERE tenant_id = 'ten_b'")
                        )
                    ).scalar_one()
                    assert foreign_cnt == 0, f"{tbl} leaked ten_b rows to ten_a"

                disp_cnt = (
                    await session.execute(text("SELECT count(*) FROM workflow_dispatch"))
                ).scalar_one()
                assert disp_cnt == 2

                with pytest.raises(ProgrammingError):
                    await session.execute(
                        text(
                            "INSERT INTO workflow_events ("
                            "id, tenant_id, run_id, step_key, event_type, "
                            "actor_type, actor_id, details_json, created_at"
                            ") VALUES ("
                            "'wfe_bad', 'ten_b', 'wfr_b1', NULL, 'x', "
                            "'user', 'u', '{}'::jsonb, :now)"
                        ),
                        {"now": now},
                    )
                await session.rollback()

            # Cross-tenant UPDATE under RLS: assert affected rowcount == 0 AND state unchanged
            async with session_maker() as session:
                await session.execute(text("SET LOCAL ROLE icpe_app_runtime"))
                await session.execute(
                    text("SELECT set_config('app.current_tenant_id', 'ten_a', true)")
                )
                upd_res = await session.execute(
                    text("UPDATE workflow_runs SET status = 'cancelled' WHERE id = 'wfr_b1'")
                )
                assert upd_res.rowcount == 0
                await session.commit()

            async with session_maker() as session:
                b1_status = (
                    await session.execute(
                        text("SELECT status FROM workflow_runs WHERE id = 'wfr_b1'")
                    )
                ).scalar_one()
                assert b1_status == "queued"

            # icpe_mcp_readonly: SELECT allowed on 6 tables, DENIED on dispatch & checkpoints
            async with session_maker() as session:
                await session.execute(text("SET LOCAL ROLE icpe_mcp_readonly"))
                await session.execute(
                    text("SELECT set_config('app.current_tenant_id', 'ten_a', true)")
                )
                for tbl in _MCP_READ_TABLES:
                    rows = (
                        (await session.execute(text(f"SELECT tenant_id FROM {tbl}")))
                        .scalars()
                        .all()
                    )
                    assert rows and all(r == "ten_a" for r in rows)

                for denied_tbl in _MCP_DENIED_TABLES:
                    with pytest.raises(ProgrammingError):
                        await session.execute(text(f"SELECT count(*) FROM {denied_tbl}"))
                    await session.rollback()
                    await session.execute(text("SET LOCAL ROLE icpe_mcp_readonly"))
                    await session.execute(
                        text("SELECT set_config('app.current_tenant_id', 'ten_a', true)")
                    )

                with pytest.raises(ProgrammingError):
                    await session.execute(
                        text("UPDATE workflow_runs SET status = 'paused' WHERE id = 'wfr_a1'")
                    )
                await session.rollback()

            # Composite FK violation (ten_a run referencing ten_b site_id)
            async with session_maker() as session:
                with pytest.raises(IntegrityError):
                    await session.execute(
                        text(
                            "INSERT INTO workflow_runs ("
                            "id, tenant_id, definition_version_id, project_id, site_id, "
                            "status, version, idempotency_key, fencing_token, attempt_count, "
                            "created_at, updated_at"
                            ") VALUES ("
                            "'wfr_fk_bad', 'ten_a', 'wfdv_a', 'proj_a', 'site_b', "
                            "'queued', 1, 'idem_fk', 0, 0, :now, :now)"
                        ),
                        {"now": now},
                    )
                await session.rollback()

            # Unique & Partial Unique constraint checks
            async with session_maker() as session:
                with pytest.raises(IntegrityError):
                    await session.execute(
                        text(
                            "INSERT INTO workflow_runs ("
                            "id, tenant_id, definition_version_id, project_id, site_id, "
                            "status, version, idempotency_key, fencing_token, attempt_count, "
                            "created_at, updated_at"
                            ") VALUES ("
                            "'wfr_dup_idem', 'ten_a', 'wfdv_a', 'proj_a', 'site_a', "
                            "'queued', 1, 'idem_a1', 0, 0, :now, :now)"
                        ),
                        {"now": now},
                    )
                await session.rollback()

                with pytest.raises(IntegrityError):
                    await session.execute(
                        text(
                            "INSERT INTO workflow_approval_requests ("
                            "id, tenant_id, run_id, step_key, target_type, target_id, "
                            "required_role, status, version, approval_context_hash, "
                            "requested_at, expires_at"
                            ") VALUES ("
                            "'wfa_dup', 'ten_a', 'wfr_a2', 'brief', 'brief', 'brf_a1', "
                            "'editor', 'pending', 1, 'h', :now, :exp)"
                        ),
                        {"now": now, "exp": exp},
                    )
                await session.rollback()

                await session.execute(
                    text(
                        "UPDATE workflow_approval_requests "
                        "SET status = 'approved' WHERE id = 'wfa_a1'"
                    )
                )
                await session.execute(
                    text(
                        "INSERT INTO workflow_approval_requests ("
                        "id, tenant_id, run_id, step_key, target_type, target_id, "
                        "required_role, status, version, approval_context_hash, "
                        "requested_at, expires_at"
                        ") VALUES ("
                        "'wfa_a2', 'ten_a', 'wfr_a2', 'brief', 'brief', 'brf_a1', "
                        "'editor', 'pending', 1, 'h', :now, :exp)"
                    ),
                    {"now": now, "exp": exp},
                )
                await session.commit()

            # Thread/run binding CHECK constraint on checkpoints & checkpoint_writes
            async with session_maker() as session:
                with pytest.raises(IntegrityError):
                    await session.execute(
                        text(
                            "INSERT INTO workflow_checkpoints ("
                            "tenant_id, run_id, thread_id, checkpoint_ns, checkpoint_id, "
                            "parent_checkpoint_id, type, checkpoint_blob, "
                            "metadata_type, metadata_blob, created_at"
                            ") VALUES ("
                            "'ten_a', 'wfr_a2', 'ten_a:wfr_a1', '', 'ck_bad', "
                            "NULL, 'msgpack', :blob, 'msgpack', :blob, :now)"
                        ),
                        {"blob": b"\x80", "now": now},
                    )
                await session.rollback()

                with pytest.raises(IntegrityError):
                    await session.execute(
                        text(
                            "INSERT INTO workflow_checkpoint_writes ("
                            "tenant_id, run_id, thread_id, checkpoint_ns, checkpoint_id, "
                            "task_id, idx, channel, type, value_blob"
                            ") VALUES ("
                            "'ten_a', 'wfr_a2', 'ten_a:wfr_a1', '', 'ck_1', "
                            "'t_bad', 0, 'ch', 'msgpack', :blob)"
                        ),
                        {"blob": b"\x80"},
                    )
                await session.rollback()
        finally:
            await engine.dispose()

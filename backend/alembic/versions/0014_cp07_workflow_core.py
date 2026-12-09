"""Add CP-07 workflow core tables, FORCE RLS, and dispatch/checkpoint grants.

Revision ID: 0014_cp07_workflow_core
Revises: 0013_cp06_workspace_settings
Create Date: 2026-12-09 01:10:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0014_cp07_workflow_core"
down_revision = "0013_cp06_workspace_settings"
branch_labels = None
depends_on = None

_JSON_VARIANT = sa.JSON().with_variant(postgresql.JSONB(), "postgresql")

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

_ALL_TABLES: tuple[str, ...] = (
    "workflow_definitions",
    "workflow_definition_versions",
    "workflow_runs",
    "workflow_step_runs",
    "workflow_approval_requests",
    "workflow_events",
    "workflow_dispatch",
    "workflow_checkpoints",
    "workflow_checkpoint_writes",
)

_MCP_READONLY_TABLES: tuple[str, ...] = (
    "workflow_definitions",
    "workflow_definition_versions",
    "workflow_runs",
    "workflow_step_runs",
    "workflow_approval_requests",
    "workflow_events",
)


def upgrade() -> None:
    op.create_table(
        "workflow_definitions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("template_key", sa.String(length=128), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("current_version", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_wf_defs_tenant_id",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_wf_defs_id_tenant"),
        sa.UniqueConstraint("tenant_id", "template_key", name="uq_wf_defs_tenant_key"),
    )
    op.create_index("ix_workflow_definitions_tenant_id", "workflow_definitions", ["tenant_id"])

    op.create_table(
        "workflow_definition_versions",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("definition_id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("graph_json", _JSON_VARIANT, nullable=False),
        sa.Column("config_json", _JSON_VARIANT, nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["definition_id", "tenant_id"],
            ["workflow_definitions.id", "workflow_definitions.tenant_id"],
            name="fk_wf_def_versions_def_tenant",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_wf_def_versions_id_tenant"),
        sa.UniqueConstraint(
            "tenant_id",
            "definition_id",
            "version",
            name="uq_wf_def_versions_key",
        ),
    )
    op.create_index(
        "ix_workflow_definition_versions_tenant_id",
        "workflow_definition_versions",
        ["tenant_id"],
    )
    op.create_index(
        "ix_workflow_definition_versions_definition_id",
        "workflow_definition_versions",
        ["definition_id"],
    )

    op.create_table(
        "workflow_runs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("definition_version_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("current_step_key", sa.String(length=64), nullable=True),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("fencing_token", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["definition_version_id", "tenant_id"],
            ["workflow_definition_versions.id", "workflow_definition_versions.tenant_id"],
            name="fk_wf_runs_def_version_tenant",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "tenant_id"],
            ["content_projects.id", "content_projects.tenant_id"],
            name="fk_wf_runs_project_tenant",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wf_runs_site_tenant",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_wf_runs_id_tenant"),
        sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_wf_runs_idem"),
    )
    op.create_index("ix_workflow_runs_tenant_id", "workflow_runs", ["tenant_id"])
    op.create_index(
        "ix_workflow_runs_definition_version_id",
        "workflow_runs",
        ["definition_version_id"],
    )
    op.create_index("ix_workflow_runs_project_id", "workflow_runs", ["project_id"])
    op.create_index("ix_workflow_runs_site_id", "workflow_runs", ["site_id"])
    op.create_index("ix_wf_runs_tenant_status", "workflow_runs", ["tenant_id", "status"])

    op.create_table(
        "workflow_step_runs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("step_key", sa.String(length=64), nullable=False),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("input_ref_json", _JSON_VARIANT, nullable=False),
        sa.Column("output_ref_json", _JSON_VARIANT, nullable=False),
        sa.Column("domain_job_id", sa.String(length=64), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "tenant_id"],
            ["workflow_runs.id", "workflow_runs.tenant_id"],
            name="fk_wf_steps_run_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "run_id",
            "step_key",
            "attempt",
            name="uq_wf_steps_run_key_attempt",
        ),
    )
    op.create_index("ix_workflow_step_runs_tenant_id", "workflow_step_runs", ["tenant_id"])
    op.create_index("ix_workflow_step_runs_run_id", "workflow_step_runs", ["run_id"])

    op.create_table(
        "workflow_approval_requests",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("step_key", sa.String(length=64), nullable=False),
        sa.Column("target_type", sa.String(length=32), nullable=False),
        sa.Column("target_id", sa.String(length=64), nullable=False),
        sa.Column("required_role", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("approval_context_hash", sa.String(length=128), nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("decided_by", sa.String(length=128), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_reason", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["run_id", "tenant_id"],
            ["workflow_runs.id", "workflow_runs.tenant_id"],
            name="fk_wf_approvals_run_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_workflow_approval_requests_tenant_id",
        "workflow_approval_requests",
        ["tenant_id"],
    )
    op.create_index(
        "ix_workflow_approval_requests_run_id",
        "workflow_approval_requests",
        ["run_id"],
    )
    op.create_index(
        "uq_wf_approvals_pending_step",
        "workflow_approval_requests",
        ["tenant_id", "run_id", "step_key"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
        sqlite_where=sa.text("status = 'pending'"),
    )
    op.create_index(
        "uq_wf_approvals_pending_target",
        "workflow_approval_requests",
        ["tenant_id", "target_type", "target_id"],
        unique=True,
        postgresql_where=sa.text("status = 'pending'"),
        sqlite_where=sa.text("status = 'pending'"),
    )

    op.create_table(
        "workflow_events",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("step_key", sa.String(length=64), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("actor_type", sa.String(length=32), nullable=False),
        sa.Column("actor_id", sa.String(length=128), nullable=True),
        sa.Column("details_json", _JSON_VARIANT, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["run_id", "tenant_id"],
            ["workflow_runs.id", "workflow_runs.tenant_id"],
            name="fk_wf_events_run_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_workflow_events_tenant_id", "workflow_events", ["tenant_id"])
    op.create_index("ix_workflow_events_run_id", "workflow_events", ["run_id"])
    op.create_index(
        "ix_wf_events_tenant_run_created",
        "workflow_events",
        ["tenant_id", "run_id", "created_at"],
    )

    op.create_table(
        "workflow_dispatch",
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["run_id", "tenant_id"],
            ["workflow_runs.id", "workflow_runs.tenant_id"],
            name="fk_wf_dispatch_run_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("run_id"),
    )
    op.create_index("ix_workflow_dispatch_tenant_id", "workflow_dispatch", ["tenant_id"])
    op.create_index(
        "ix_wf_dispatch_due",
        "workflow_dispatch",
        ["status", "available_at", "lease_expires_at"],
    )

    op.create_table(
        "workflow_checkpoints",
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("thread_id", sa.String(length=140), nullable=False),
        sa.Column("checkpoint_ns", sa.String(length=128), server_default="", nullable=False),
        sa.Column("checkpoint_id", sa.String(length=128), nullable=False),
        sa.Column("parent_checkpoint_id", sa.String(length=128), nullable=True),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("checkpoint_blob", sa.LargeBinary(), nullable=False),
        sa.Column("metadata_type", sa.String(length=64), nullable=False),
        sa.Column("metadata_blob", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "thread_id = tenant_id || ':' || run_id",
            name="ck_wf_checkpoints_thread_run",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "tenant_id"],
            ["workflow_runs.id", "workflow_runs.tenant_id"],
            name="fk_wf_checkpoints_run_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("tenant_id", "thread_id", "checkpoint_ns", "checkpoint_id"),
    )
    op.create_index("ix_workflow_checkpoints_run_id", "workflow_checkpoints", ["run_id"])

    op.create_table(
        "workflow_checkpoint_writes",
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("run_id", sa.String(length=64), nullable=False),
        sa.Column("thread_id", sa.String(length=140), nullable=False),
        sa.Column("checkpoint_ns", sa.String(length=128), server_default="", nullable=False),
        sa.Column("checkpoint_id", sa.String(length=128), nullable=False),
        sa.Column("task_id", sa.String(length=128), nullable=False),
        sa.Column("idx", sa.Integer(), nullable=False),
        sa.Column("channel", sa.String(length=128), nullable=False),
        sa.Column("type", sa.String(length=64), nullable=False),
        sa.Column("value_blob", sa.LargeBinary(), nullable=False),
        sa.CheckConstraint(
            "thread_id = tenant_id || ':' || run_id",
            name="ck_wf_checkpoint_writes_thread_run",
        ),
        sa.ForeignKeyConstraint(
            ["run_id", "tenant_id"],
            ["workflow_runs.id", "workflow_runs.tenant_id"],
            name="fk_wf_checkpoint_writes_run_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "tenant_id",
            "thread_id",
            "checkpoint_ns",
            "checkpoint_id",
            "task_id",
            "idx",
        ),
    )
    op.create_index(
        "ix_workflow_checkpoint_writes_run_id",
        "workflow_checkpoint_writes",
        ["run_id"],
    )

    if op.get_bind().dialect.name == "postgresql":
        for table_name in _TENANT_RLS_TABLES:
            op.execute(f"ALTER TABLE {table_name} ENABLE ROW LEVEL SECURITY;")
            op.execute(f"ALTER TABLE {table_name} FORCE ROW LEVEL SECURITY;")
            op.execute(
                f"""
                CREATE POLICY {table_name}_tenant_isolation ON {table_name}
                FOR ALL
                USING (tenant_id = current_setting('app.current_tenant_id', true))
                WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));
                """
            )

        all_tables_sql = ", ".join(_ALL_TABLES)
        mcp_tables_sql = ", ".join(_MCP_READONLY_TABLES)
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                    GRANT SELECT, INSERT, UPDATE, DELETE
                        ON {all_tables_sql} TO icpe_app_runtime;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                    GRANT SELECT ON {mcp_tables_sql} TO icpe_mcp_readonly;
                END IF;
            END $$;
            """
        )


def downgrade() -> None:
    for table_name in reversed(_ALL_TABLES):
        op.drop_table(table_name)

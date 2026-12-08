"""Add tenant_settings table for CP-06 workspace administration.

Revision ID: 0013_cp06_workspace_settings
Revises: 0012_cp05_wp_media_objects
Create Date: 2026-12-08 03:45:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0013_cp06_workspace_settings"
down_revision = "0012_cp05_wp_media_objects"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "tenant_settings",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("workspace_display_name", sa.String(length=120), nullable=True),
        sa.Column("default_locale", sa.String(length=16), nullable=False, server_default="fa-IR"),
        sa.Column(
            "default_tone",
            sa.String(length=32),
            nullable=False,
            server_default="professional",
        ),
        sa.Column("default_site_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "default_locale IN ('fa-IR', 'en-US')",
            name="ck_tenant_settings_default_locale",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_tenant_settings_tenant_id",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["default_site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_tenant_settings_default_site_tenant",
            ondelete="SET NULL (default_site_id)",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", name="uq_tenant_settings_tenant_id"),
    )
    op.create_index("ix_tenant_settings_tenant_id", "tenant_settings", ["tenant_id"])
    op.create_index("ix_tenant_settings_default_site_id", "tenant_settings", ["default_site_id"])

    if op.get_bind().dialect.name == "postgresql":
        op.execute("ALTER TABLE tenant_settings ENABLE ROW LEVEL SECURITY;")
        op.execute("ALTER TABLE tenant_settings FORCE ROW LEVEL SECURITY;")
        op.execute(
            """
            CREATE POLICY tenant_settings_tenant_isolation ON tenant_settings
            FOR ALL
            USING (tenant_id = current_setting('app.current_tenant_id', true))
            WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true));
            """
        )
        op.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                    GRANT SELECT, INSERT, UPDATE, DELETE
                        ON tenant_settings TO icpe_app_runtime;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                    GRANT SELECT ON tenant_settings TO icpe_mcp_readonly;
                END IF;
            END $$;
            """
        )


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            """
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                    REVOKE ALL ON tenant_settings FROM icpe_mcp_readonly;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                    REVOKE ALL ON tenant_settings FROM icpe_app_runtime;
                END IF;
            END $$;
            """
        )
        op.execute(
            "DROP POLICY IF EXISTS tenant_settings_tenant_isolation ON tenant_settings;"
        )
        op.execute("ALTER TABLE tenant_settings NO FORCE ROW LEVEL SECURITY;")
        op.execute("ALTER TABLE tenant_settings DISABLE ROW LEVEL SECURITY;")

    op.drop_index("ix_tenant_settings_default_site_id", table_name="tenant_settings")
    op.drop_index("ix_tenant_settings_tenant_id", table_name="tenant_settings")
    op.drop_table("tenant_settings")

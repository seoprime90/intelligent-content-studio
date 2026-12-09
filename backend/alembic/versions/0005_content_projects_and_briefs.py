"""Add content_projects, content_project_keywords, and content_briefs with tenant RLS.

Revision ID: 0005_content_projects_and_briefs
Revises: 0004_internal_auth
Create Date: 2026-12-02 16:20:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0005_content_projects_and_briefs"
down_revision = "0004_internal_auth"
branch_labels = None
depends_on = None

NEW_TENANT_TABLES = (
    "content_projects",
    "content_project_keywords",
    "content_briefs",
)


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

    op.create_table(
        "content_projects",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=400), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("language", sa.String(length=16), nullable=False),
        sa.Column("created_by", sa.String(length=128), nullable=True),
        sa.Column("approved_brief_id", sa.String(length=64), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_content_projects_tenant_id", "content_projects", ["tenant_id"])
    op.create_index("ix_content_projects_site_id", "content_projects", ["site_id"])
    op.create_index(
        "ix_content_projects_tenant_site", "content_projects", ["tenant_id", "site_id"]
    )

    op.create_table(
        "content_project_keywords",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("keyword_id", sa.String(length=64), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["keyword_id"], ["keywords.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["content_projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "keyword_id", name="uq_content_project_keyword"),
    )
    op.create_index(
        "ix_content_project_keywords_tenant_id", "content_project_keywords", ["tenant_id"]
    )
    op.create_index(
        "ix_content_project_keywords_project_id", "content_project_keywords", ["project_id"]
    )
    op.create_index(
        "ix_content_project_keywords_keyword_id", "content_project_keywords", ["keyword_id"]
    )
    op.create_index(
        "ix_content_project_keywords_tenant_project",
        "content_project_keywords",
        ["tenant_id", "project_id"],
    )

    op.create_table(
        "content_briefs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("eligible_for_production", sa.Boolean(), nullable=False),
        sa.Column("brief_json", json_type, nullable=False),
        sa.Column("ai_provider_name", sa.String(length=128), nullable=True),
        sa.Column("ai_model_key", sa.String(length=160), nullable=True),
        sa.Column("ai_correlation_id", sa.String(length=64), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("measured_cost_usd", sa.Float(), nullable=True),
        sa.Column("estimated_cost_usd", sa.Float(), nullable=True),
        sa.Column("cost_basis", sa.String(length=32), nullable=False),
        sa.Column("submitted_by", sa.String(length=128), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewed_by", sa.String(length=128), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["project_id"], ["content_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_content_briefs_tenant_id", "content_briefs", ["tenant_id"])
    op.create_index("ix_content_briefs_project_id", "content_briefs", ["project_id"])
    op.create_index("ix_content_briefs_site_id", "content_briefs", ["site_id"])
    op.create_index("ix_content_briefs_tenant_project", "content_briefs", ["tenant_id", "project_id"])

    for tbl in NEW_TENANT_TABLES:
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY {tbl}_tenant_isolation ON {tbl}
            FOR ALL
            USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''))
            WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''));
            """
        )

    table_list = ", ".join(NEW_TENANT_TABLES)
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON {table_list} TO icpe_app_runtime;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                GRANT SELECT ON {table_list} TO icpe_mcp_readonly;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    table_list = ", ".join(NEW_TENANT_TABLES)
    op.execute(
        f"""
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                REVOKE ALL ON {table_list} FROM icpe_mcp_readonly;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                REVOKE ALL ON {table_list} FROM icpe_app_runtime;
            END IF;
        END $$;
        """
    )

    for tbl in reversed(NEW_TENANT_TABLES):
        op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
        op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_index("ix_content_briefs_tenant_project", table_name="content_briefs")
    op.drop_index("ix_content_briefs_site_id", table_name="content_briefs")
    op.drop_index("ix_content_briefs_project_id", table_name="content_briefs")
    op.drop_index("ix_content_briefs_tenant_id", table_name="content_briefs")
    op.drop_table("content_briefs")

    op.drop_index(
        "ix_content_project_keywords_tenant_project", table_name="content_project_keywords"
    )
    op.drop_index("ix_content_project_keywords_keyword_id", table_name="content_project_keywords")
    op.drop_index("ix_content_project_keywords_project_id", table_name="content_project_keywords")
    op.drop_index("ix_content_project_keywords_tenant_id", table_name="content_project_keywords")
    op.drop_table("content_project_keywords")

    op.drop_index("ix_content_projects_tenant_site", table_name="content_projects")
    op.drop_index("ix_content_projects_site_id", table_name="content_projects")
    op.drop_index("ix_content_projects_tenant_id", table_name="content_projects")
    op.drop_table("content_projects")

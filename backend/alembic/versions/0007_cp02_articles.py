"""Add articles table, composite FKs, approved_article_id, and tenant RLS.

Revision ID: 0007_cp02_articles
Revises: 0006_cp01_composite_fks
Create Date: 2026-12-03 01:30:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0007_cp02_articles"
down_revision = "0006_cp01_composite_fks"
branch_labels = None
depends_on = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

    op.create_table(
        "articles",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("brief_id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("ready_for_handoff", sa.Boolean(), nullable=False),
        sa.Column("title", sa.String(length=400), nullable=False),
        sa.Column("slug", sa.String(length=255), nullable=True),
        sa.Column("excerpt", sa.Text(), nullable=True),
        sa.Column("language", sa.String(length=16), nullable=False),
        sa.Column("blocks_json", json_type, nullable=False),
        sa.Column("serialized_html", sa.Text(), nullable=False),
        sa.Column("word_count", sa.Integer(), nullable=False),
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
        sa.ForeignKeyConstraint(["brief_id"], ["content_briefs.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["project_id"], ["content_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["project_id", "tenant_id", "site_id"],
            ["content_projects.id", "content_projects.tenant_id", "content_projects.site_id"],
            name="fk_articles_project_tenant_site",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["brief_id", "project_id", "tenant_id"],
            ["content_briefs.id", "content_briefs.project_id", "content_briefs.tenant_id"],
            name="fk_articles_brief_project_tenant",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_articles_site_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "project_id", "tenant_id", name="uq_articles_id_project_tenant"),
        sa.UniqueConstraint("project_id", "version", name="uq_articles_project_version"),
    )
    op.create_index("ix_articles_tenant_id", "articles", ["tenant_id"])
    op.create_index("ix_articles_project_id", "articles", ["project_id"])
    op.create_index("ix_articles_site_id", "articles", ["site_id"])
    op.create_index("ix_articles_brief_id", "articles", ["brief_id"])
    op.create_index("ix_articles_tenant_project", "articles", ["tenant_id", "project_id"])
    op.create_index(
        "uq_articles_one_ready_per_project",
        "articles",
        ["project_id"],
        unique=True,
        postgresql_where=sa.text("ready_for_handoff IS TRUE"),
    )

    op.add_column(
        "content_projects",
        sa.Column("approved_article_id", sa.String(length=64), nullable=True),
    )
    op.create_foreign_key(
        "fk_content_projects_approved_article",
        "content_projects",
        "articles",
        ["approved_article_id", "id", "tenant_id"],
        ["id", "project_id", "tenant_id"],
    )

    op.execute("ALTER TABLE articles ENABLE ROW LEVEL SECURITY;")
    op.execute(
        """
        CREATE POLICY articles_tenant_isolation ON articles
        FOR ALL
        USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''))
        WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''));
        """
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE ON articles TO icpe_app_runtime;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                GRANT SELECT ON articles TO icpe_mcp_readonly;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                REVOKE ALL ON articles FROM icpe_mcp_readonly;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                REVOKE ALL ON articles FROM icpe_app_runtime;
            END IF;
        END $$;
        """
    )
    op.execute("DROP POLICY IF EXISTS articles_tenant_isolation ON articles;")
    op.execute("ALTER TABLE articles DISABLE ROW LEVEL SECURITY;")

    op.drop_constraint(
        "fk_content_projects_approved_article", "content_projects", type_="foreignkey"
    )
    op.drop_column("content_projects", "approved_article_id")

    op.drop_index("uq_articles_one_ready_per_project", table_name="articles")
    op.drop_index("ix_articles_tenant_project", table_name="articles")
    op.drop_index("ix_articles_brief_id", table_name="articles")
    op.drop_index("ix_articles_site_id", table_name="articles")
    op.drop_index("ix_articles_project_id", table_name="articles")
    op.drop_index("ix_articles_tenant_id", table_name="articles")
    op.drop_table("articles")

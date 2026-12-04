"""Add trusted_external_sources, article_seo_enrichments, composite FKs, and tenant RLS.

Revision ID: 0008_cp03_seo_enrichments
Revises: 0007_cp02_articles
Create Date: 2026-12-04 16:10:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0008_cp03_seo_enrichments"
down_revision = "0007_cp02_articles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

    op.create_table(
        "trusted_external_sources",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=True),
        sa.Column("domain", sa.String(length=255), nullable=False),
        sa.Column("label", sa.String(length=255), nullable=False),
        sa.Column("category", sa.String(length=64), nullable=False, server_default="general"),
        sa.Column("language", sa.String(length=16), nullable=False, server_default="fa"),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_trusted_sources_site_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_trusted_external_sources_tenant_id", "trusted_external_sources", ["tenant_id"]
    )
    op.create_index("ix_trusted_external_sources_site_id", "trusted_external_sources", ["site_id"])
    op.create_index(
        "ix_trusted_sources_tenant_site", "trusted_external_sources", ["tenant_id", "site_id"]
    )
    op.create_index(
        "uq_trusted_sources_site_domain",
        "trusted_external_sources",
        ["tenant_id", "site_id", "domain"],
        unique=True,
        postgresql_where=sa.text("site_id IS NOT NULL"),
    )
    op.create_index(
        "uq_trusted_sources_tenant_domain",
        "trusted_external_sources",
        ["tenant_id", "domain"],
        unique=True,
        postgresql_where=sa.text("site_id IS NULL"),
    )

    op.create_table(
        "article_seo_enrichments",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("article_id", sa.String(length=64), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="draft"),
        sa.Column(
            "ready_for_handoff", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("seo_title", sa.String(length=400), nullable=False),
        sa.Column("meta_description", sa.Text(), nullable=False, server_default=""),
        sa.Column("slug", sa.String(length=255), nullable=False),
        sa.Column("canonical_url", sa.String(length=1000), nullable=True),
        sa.Column("robots_json", json_type, nullable=False),
        sa.Column("focus_keyword", sa.String(length=300), nullable=False, server_default=""),
        sa.Column("secondary_keywords_json", json_type, nullable=False),
        sa.Column("internal_links_json", json_type, nullable=False),
        sa.Column("external_links_json", json_type, nullable=False),
        sa.Column("schema_json", json_type, nullable=False),
        sa.Column("rank_math_payload_json", json_type, nullable=False),
        sa.Column("seo_score", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("validation_results_json", json_type, nullable=False),
        sa.Column(
            "validation_passed", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("ai_provider_name", sa.String(length=128), nullable=True),
        sa.Column("ai_model_key", sa.String(length=160), nullable=True),
        sa.Column("ai_correlation_id", sa.String(length=64), nullable=True),
        sa.Column("input_tokens", sa.Integer(), nullable=True),
        sa.Column("output_tokens", sa.Integer(), nullable=True),
        sa.Column("measured_cost_usd", sa.Float(), nullable=True),
        sa.Column("estimated_cost_usd", sa.Float(), nullable=True),
        sa.Column("cost_basis", sa.String(length=32), nullable=False, server_default="unknown"),
        sa.Column("submitted_by", sa.String(length=128), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reviewed_by", sa.String(length=128), nullable=True),
        sa.Column("reviewed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decision_note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["content_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["article_id", "project_id", "tenant_id"],
            ["articles.id", "articles.project_id", "articles.tenant_id"],
            name="fk_seo_article_project_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "tenant_id", "site_id"],
            ["content_projects.id", "content_projects.tenant_id", "content_projects.site_id"],
            name="fk_seo_project_tenant_site",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_seo_site_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "id",
            "article_id",
            "project_id",
            "tenant_id",
            name="uq_seo_id_article_project_tenant",
        ),
        sa.UniqueConstraint("article_id", "version", name="uq_seo_article_version"),
    )
    op.create_index(
        "ix_article_seo_enrichments_tenant_id", "article_seo_enrichments", ["tenant_id"]
    )
    op.create_index(
        "ix_article_seo_enrichments_project_id", "article_seo_enrichments", ["project_id"]
    )
    op.create_index("ix_article_seo_enrichments_site_id", "article_seo_enrichments", ["site_id"])
    op.create_index(
        "ix_article_seo_enrichments_article_id", "article_seo_enrichments", ["article_id"]
    )
    op.create_index("ix_seo_tenant_article", "article_seo_enrichments", ["tenant_id", "article_id"])
    op.create_index(
        "uq_seo_one_ready_per_article",
        "article_seo_enrichments",
        ["article_id"],
        unique=True,
        postgresql_where=sa.text("ready_for_handoff IS TRUE"),
    )

    op.add_column(
        "content_projects",
        sa.Column("approved_seo_enrichment_id", sa.String(length=64), nullable=True),
    )
    op.create_foreign_key(
        "fk_content_projects_approved_seo",
        "content_projects",
        "article_seo_enrichments",
        ["approved_seo_enrichment_id", "approved_article_id", "id", "tenant_id"],
        ["id", "article_id", "project_id", "tenant_id"],
    )

    for tbl in ("trusted_external_sources", "article_seo_enrichments"):
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY {tbl}_tenant_isolation ON {tbl}
            FOR ALL
            USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''))
            WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''));
            """
        )
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                    GRANT SELECT, INSERT, UPDATE, DELETE ON {tbl} TO icpe_app_runtime;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                    GRANT SELECT ON {tbl} TO icpe_mcp_readonly;
                END IF;
            END $$;
            """
        )


def downgrade() -> None:
    for tbl in ("article_seo_enrichments", "trusted_external_sources"):
        op.execute(
            f"""
            DO $$
            BEGIN
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                    REVOKE ALL ON {tbl} FROM icpe_mcp_readonly;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                    REVOKE ALL ON {tbl} FROM icpe_app_runtime;
                END IF;
            END $$;
            """
        )
        op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
        op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_constraint("fk_content_projects_approved_seo", "content_projects", type_="foreignkey")
    op.drop_column("content_projects", "approved_seo_enrichment_id")

    op.drop_index("uq_seo_one_ready_per_article", table_name="article_seo_enrichments")
    op.drop_index("ix_seo_tenant_article", table_name="article_seo_enrichments")
    op.drop_index("ix_article_seo_enrichments_article_id", table_name="article_seo_enrichments")
    op.drop_index("ix_article_seo_enrichments_site_id", table_name="article_seo_enrichments")
    op.drop_index("ix_article_seo_enrichments_project_id", table_name="article_seo_enrichments")
    op.drop_index("ix_article_seo_enrichments_tenant_id", table_name="article_seo_enrichments")
    op.drop_table("article_seo_enrichments")

    op.drop_index("uq_trusted_sources_tenant_domain", table_name="trusted_external_sources")
    op.drop_index("uq_trusted_sources_site_domain", table_name="trusted_external_sources")
    op.drop_index("ix_trusted_sources_tenant_site", table_name="trusted_external_sources")
    op.drop_index("ix_trusted_external_sources_site_id", table_name="trusted_external_sources")
    op.drop_index("ix_trusted_external_sources_tenant_id", table_name="trusted_external_sources")
    op.drop_table("trusted_external_sources")

"""Add CP-04 WordPress publisher tables, composite FKs, FORCE RLS, and dispatch index.

Revision ID: 0009_cp04_wordpress_publisher
Revises: 0008_cp03_seo_enrichments
Create Date: 2026-12-06 11:40:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0009_cp04_wordpress_publisher"
down_revision = "0008_cp03_seo_enrichments"
branch_labels = None
depends_on = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

    # 1. wordpress_site_capabilities (tenant-scoped, 1:1 per site_id)
    op.create_table(
        "wordpress_site_capabilities",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("wp_version", sa.String(length=64), nullable=True),
        sa.Column(
            "rest_api_available", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "gutenberg_supported", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column("post_types_json", json_type, nullable=False),
        sa.Column("categories_json", json_type, nullable=False),
        sa.Column("tags_json", json_type, nullable=False),
        sa.Column(
            "media_upload_supported", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "rankmath_detected", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "rankmath_advertised_mode",
            sa.String(length=32),
            nullable=False,
            server_default="none",
        ),
        sa.Column(
            "rankmath_write_verified", sa.Boolean(), nullable=False, server_default=sa.text("false")
        ),
        sa.Column(
            "icpe_correlation_meta_advertised",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "icpe_correlation_meta_verified",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column("discovered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wp_capabilities_site_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("site_id", name="uq_wp_capabilities_site"),
        sa.UniqueConstraint("site_id", "tenant_id", name="uq_wp_capabilities_site_tenant"),
        sa.CheckConstraint(
            "rankmath_advertised_mode IN ('rest_meta', 'rankmath_api', 'none')",
            name="ck_wp_capabilities_rankmath_mode",
        ),
    )
    op.create_index(
        "ix_wordpress_site_capabilities_tenant_id",
        "wordpress_site_capabilities",
        ["tenant_id"],
    )
    op.create_index(
        "ix_wordpress_site_capabilities_site_id",
        "wordpress_site_capabilities",
        ["site_id"],
    )

    # 2. wordpress_post_mappings (tenant-scoped, strict draft-only invariant)
    op.create_table(
        "wordpress_post_mappings",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("article_id", sa.String(length=64), nullable=False),
        sa.Column("article_version", sa.Integer(), nullable=False),
        sa.Column("seo_enrichment_id", sa.String(length=64), nullable=False),
        sa.Column("seo_version", sa.Integer(), nullable=False),
        sa.Column("remote_modified_gmt", sa.String(length=64), nullable=True),
        sa.Column("wp_post_id", sa.String(length=64), nullable=False),
        sa.Column("wp_post_type", sa.String(length=64), nullable=False, server_default="post"),
        sa.Column(
            "requested_status", sa.String(length=32), nullable=False, server_default="draft"
        ),
        sa.Column("remote_status", sa.String(length=32), nullable=True),
        sa.Column("wp_edit_url", sa.String(length=1000), nullable=True),
        sa.Column("wp_preview_url", sa.String(length=1000), nullable=True),
        sa.Column("sync_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("seo_sync_error", sa.Text(), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["content_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["seo_enrichment_id"], ["article_seo_enrichments.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wp_mappings_site_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "tenant_id", "site_id"],
            ["content_projects.id", "content_projects.tenant_id", "content_projects.site_id"],
            name="fk_wp_mappings_project_tenant_site",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["article_id", "project_id", "tenant_id"],
            ["articles.id", "articles.project_id", "articles.tenant_id"],
            name="fk_wp_mappings_article_project_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["seo_enrichment_id", "article_id", "project_id", "tenant_id"],
            [
                "article_seo_enrichments.id",
                "article_seo_enrichments.article_id",
                "article_seo_enrichments.project_id",
                "article_seo_enrichments.tenant_id",
            ],
            name="fk_wp_mappings_seo_article_project_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("site_id", "wp_post_id", name="uq_wp_mappings_site_post"),
        sa.UniqueConstraint("project_id", "site_id", name="uq_wp_mappings_project_site"),
        sa.CheckConstraint("requested_status = 'draft'", name="ck_wp_mappings_draft_only"),
    )
    op.create_index(
        "ix_wordpress_post_mappings_tenant_id", "wordpress_post_mappings", ["tenant_id"]
    )
    op.create_index("ix_wordpress_post_mappings_site_id", "wordpress_post_mappings", ["site_id"])
    op.create_index(
        "ix_wordpress_post_mappings_project_id", "wordpress_post_mappings", ["project_id"]
    )
    op.create_index(
        "ix_wordpress_post_mappings_article_id", "wordpress_post_mappings", ["article_id"]
    )
    op.create_index(
        "ix_wordpress_post_mappings_seo_enrichment_id",
        "wordpress_post_mappings",
        ["seo_enrichment_id"],
    )

    # 3. wordpress_sync_jobs (tenant-scoped PostgreSQL source of truth)
    op.create_table(
        "wordpress_sync_jobs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("article_id", sa.String(length=64), nullable=False),
        sa.Column("article_version", sa.Integer(), nullable=False),
        sa.Column("seo_enrichment_id", sa.String(length=64), nullable=False),
        sa.Column("seo_version", sa.Integer(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("job_type", sa.String(length=32), nullable=False),
        sa.Column(
            "requested_status", sa.String(length=32), nullable=False, server_default="draft"
        ),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="4"),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by", sa.String(length=128), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("wp_post_id", sa.String(length=64), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["content_projects.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["article_id"], ["articles.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["seo_enrichment_id"], ["article_seo_enrichments.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wp_jobs_site_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["project_id", "tenant_id", "site_id"],
            ["content_projects.id", "content_projects.tenant_id", "content_projects.site_id"],
            name="fk_wp_jobs_project_tenant_site",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["article_id", "project_id", "tenant_id"],
            ["articles.id", "articles.project_id", "articles.tenant_id"],
            name="fk_wp_jobs_article_project_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["seo_enrichment_id", "article_id", "project_id", "tenant_id"],
            [
                "article_seo_enrichments.id",
                "article_seo_enrichments.article_id",
                "article_seo_enrichments.project_id",
                "article_seo_enrichments.tenant_id",
            ],
            name="fk_wp_jobs_seo_article_project_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_wp_sync_jobs_id_tenant"),
        sa.UniqueConstraint(
            "tenant_id", "idempotency_key", name="uq_wp_sync_jobs_tenant_idempotency"
        ),
        sa.CheckConstraint("requested_status = 'draft'", name="ck_wp_jobs_draft_only"),
    )
    op.create_index("ix_wordpress_sync_jobs_tenant_id", "wordpress_sync_jobs", ["tenant_id"])
    op.create_index("ix_wordpress_sync_jobs_site_id", "wordpress_sync_jobs", ["site_id"])
    op.create_index("ix_wordpress_sync_jobs_project_id", "wordpress_sync_jobs", ["project_id"])
    op.create_index("ix_wordpress_sync_jobs_article_id", "wordpress_sync_jobs", ["article_id"])
    op.create_index(
        "ix_wordpress_sync_jobs_seo_enrichment_id",
        "wordpress_sync_jobs",
        ["seo_enrichment_id"],
    )
    op.create_index(
        "uq_wp_sync_one_active_per_project",
        "wordpress_sync_jobs",
        ["project_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('queued', 'running')"),
    )

    # 4. wordpress_sync_events (tenant-scoped, append-only audit log)
    op.create_table(
        "wordpress_sync_events",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("step", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("details_json", json_type, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["job_id"], ["wordpress_sync_jobs.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["wordpress_sync_jobs.id", "wordpress_sync_jobs.tenant_id"],
            name="fk_wp_events_job_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_wordpress_sync_events_tenant_id", "wordpress_sync_events", ["tenant_id"])
    op.create_index("ix_wordpress_sync_events_job_id", "wordpress_sync_events", ["job_id"])
    op.create_index(
        "ix_wp_sync_events_tenant_job", "wordpress_sync_events", ["tenant_id", "job_id"]
    )

    # 5. wordpress_sync_dispatch (global non-sensitive control-plane dispatch index)
    op.create_table(
        "wordpress_sync_dispatch",
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["wordpress_sync_jobs.id", "wordpress_sync_jobs.tenant_id"],
            name="fk_wp_dispatch_job_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("job_id"),
        sa.CheckConstraint("status IN ('queued', 'running', 'done')", name="ck_wp_dispatch_status"),
    )
    op.create_index(
        "ix_wordpress_sync_dispatch_tenant_id", "wordpress_sync_dispatch", ["tenant_id"]
    )
    op.create_index(
        "ix_wp_dispatch_due", "wordpress_sync_dispatch", ["status", "available_at"]
    )

    # Enable and FORCE RLS on the 4 tenant-scoped tables only.
    for tbl in (
        "wordpress_site_capabilities",
        "wordpress_post_mappings",
        "wordpress_sync_jobs",
        "wordpress_sync_events",
    ):
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY {tbl}_tenant_isolation ON {tbl}
            FOR ALL
            USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''))
            WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), ''));
            """
        )

    # Least-privilege grants:
    # - wordpress_sync_events is append-only (SELECT, INSERT) for icpe_app_runtime.
    # - wordpress_sync_dispatch is an explicit control-plane RLS exception for icpe_app_runtime
    #   and has ZERO grants for icpe_mcp_readonly.
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                GRANT SELECT, INSERT, UPDATE, DELETE
                    ON wordpress_site_capabilities TO icpe_app_runtime;
                GRANT SELECT, INSERT, UPDATE, DELETE
                    ON wordpress_post_mappings TO icpe_app_runtime;
                GRANT SELECT, INSERT, UPDATE
                    ON wordpress_sync_jobs TO icpe_app_runtime;
                GRANT SELECT, INSERT
                    ON wordpress_sync_events TO icpe_app_runtime;
                GRANT SELECT, INSERT, UPDATE, DELETE
                    ON wordpress_sync_dispatch TO icpe_app_runtime;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                GRANT SELECT ON wordpress_site_capabilities TO icpe_mcp_readonly;
                GRANT SELECT ON wordpress_post_mappings TO icpe_mcp_readonly;
                GRANT SELECT ON wordpress_sync_jobs TO icpe_mcp_readonly;
                GRANT SELECT ON wordpress_sync_events TO icpe_mcp_readonly;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    for tbl in (
        "wordpress_sync_dispatch",
        "wordpress_sync_events",
        "wordpress_sync_jobs",
        "wordpress_post_mappings",
        "wordpress_site_capabilities",
    ):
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

    for tbl in (
        "wordpress_sync_events",
        "wordpress_sync_jobs",
        "wordpress_post_mappings",
        "wordpress_site_capabilities",
    ):
        op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
        op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_index("ix_wp_dispatch_due", table_name="wordpress_sync_dispatch")
    op.drop_index("ix_wordpress_sync_dispatch_tenant_id", table_name="wordpress_sync_dispatch")
    op.drop_table("wordpress_sync_dispatch")

    op.drop_index("ix_wp_sync_events_tenant_job", table_name="wordpress_sync_events")
    op.drop_index("ix_wordpress_sync_events_job_id", table_name="wordpress_sync_events")
    op.drop_index("ix_wordpress_sync_events_tenant_id", table_name="wordpress_sync_events")
    op.drop_table("wordpress_sync_events")

    op.drop_index("uq_wp_sync_one_active_per_project", table_name="wordpress_sync_jobs")
    op.drop_index("ix_wordpress_sync_jobs_seo_enrichment_id", table_name="wordpress_sync_jobs")
    op.drop_index("ix_wordpress_sync_jobs_article_id", table_name="wordpress_sync_jobs")
    op.drop_index("ix_wordpress_sync_jobs_project_id", table_name="wordpress_sync_jobs")
    op.drop_index("ix_wordpress_sync_jobs_site_id", table_name="wordpress_sync_jobs")
    op.drop_index("ix_wordpress_sync_jobs_tenant_id", table_name="wordpress_sync_jobs")
    op.drop_table("wordpress_sync_jobs")

    op.drop_index(
        "ix_wordpress_post_mappings_seo_enrichment_id", table_name="wordpress_post_mappings"
    )
    op.drop_index("ix_wordpress_post_mappings_article_id", table_name="wordpress_post_mappings")
    op.drop_index("ix_wordpress_post_mappings_project_id", table_name="wordpress_post_mappings")
    op.drop_index("ix_wordpress_post_mappings_site_id", table_name="wordpress_post_mappings")
    op.drop_index("ix_wordpress_post_mappings_tenant_id", table_name="wordpress_post_mappings")
    op.drop_table("wordpress_post_mappings")

    op.drop_index(
        "ix_wordpress_site_capabilities_site_id", table_name="wordpress_site_capabilities"
    )
    op.drop_index(
        "ix_wordpress_site_capabilities_tenant_id", table_name="wordpress_site_capabilities"
    )
    op.drop_table("wordpress_site_capabilities")

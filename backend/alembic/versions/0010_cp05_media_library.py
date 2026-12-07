"""Add CP-05 Media Library tables, partial SHA-256 index, composite FKs, FORCE RLS, and dispatch.

Revision ID: 0010_cp05_media_library
Revises: 0009_cp04_wordpress_publisher
Create Date: 2026-12-06 23:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0010_cp05_media_library"
down_revision = "0009_cp04_wordpress_publisher"
branch_labels = None
depends_on = None


def upgrade() -> None:
    json_type = sa.JSON().with_variant(postgresql.JSONB(astext_type=sa.Text()), "postgresql")

    # 1. media_assets (canonical tenant-owned media assets)
    op.create_table(
        "media_assets",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=True),
        sa.Column("sha256_original", sa.String(length=64), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=False),
        sa.Column("mime_type", sa.String(length=64), nullable=False),
        sa.Column("byte_size", sa.BigInteger(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("height", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("storage_bucket", sa.String(length=128), nullable=False),
        sa.Column("original_object_key", sa.String(length=512), nullable=False),
        sa.Column("variants_json", json_type, nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False, server_default=""),
        sa.Column("alt_text", sa.String(length=512), nullable=False, server_default=""),
        sa.Column("caption", sa.Text(), nullable=False, server_default=""),
        sa.Column("category", sa.String(length=128), nullable=False, server_default="general"),
        sa.Column("tags_json", json_type, nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="processing"),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_media_assets_site_tenant",
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_media_assets_id_tenant"),
    )
    op.create_index("ix_media_assets_tenant_id", "media_assets", ["tenant_id"])
    op.create_index("ix_media_assets_site_id", "media_assets", ["site_id"])
    op.create_index("ix_media_assets_sha256_original", "media_assets", ["sha256_original"])
    op.create_index(
        "uq_media_assets_tenant_sha256_active",
        "media_assets",
        ["tenant_id", "sha256_original"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
        sqlite_where=sa.text("deleted_at IS NULL"),
    )

    # 2. media_asset_usages
    op.create_table(
        "media_asset_usages",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("media_asset_id", sa.String(length=64), nullable=False),
        sa.Column("project_id", sa.String(length=64), nullable=False),
        sa.Column("article_id", sa.String(length=64), nullable=False),
        sa.Column("article_version", sa.Integer(), nullable=False),
        sa.Column("block_index", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["media_asset_id", "tenant_id"],
            ["media_assets.id", "media_assets.tenant_id"],
            name="fk_media_usages_asset_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["article_id", "project_id", "tenant_id"],
            ["articles.id", "articles.project_id", "articles.tenant_id"],
            name="fk_media_usages_article_project_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "media_asset_id",
            "article_id",
            "article_version",
            "block_index",
            name="uq_media_asset_usages_ref",
        ),
    )
    op.create_index("ix_media_asset_usages_tenant_id", "media_asset_usages", ["tenant_id"])
    op.create_index(
        "ix_media_asset_usages_media_asset_id", "media_asset_usages", ["media_asset_id"]
    )
    op.create_index("ix_media_asset_usages_project_id", "media_asset_usages", ["project_id"])
    op.create_index("ix_media_asset_usages_article_id", "media_asset_usages", ["article_id"])

    # 3. wordpress_media_mappings
    op.create_table(
        "wordpress_media_mappings",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("media_asset_id", sa.String(length=64), nullable=False),
        sa.Column("sha256_uploaded", sa.String(length=64), nullable=False),
        sa.Column("wp_media_id", sa.String(length=64), nullable=True),
        sa.Column("wp_source_url", sa.Text(), nullable=True),
        sa.Column("wp_mime_type", sa.String(length=64), nullable=True),
        sa.Column("sync_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wp_media_mappings_site_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["media_asset_id", "tenant_id"],
            ["media_assets.id", "media_assets.tenant_id"],
            name="fk_wp_media_mappings_asset_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "tenant_id",
            "site_id",
            "media_asset_id",
            name="uq_wp_media_mappings_tenant_site_asset",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "site_id",
            "sha256_uploaded",
            name="uq_wp_media_mappings_tenant_site_sha256",
        ),
    )
    op.create_index(
        "ix_wordpress_media_mappings_tenant_id", "wordpress_media_mappings", ["tenant_id"]
    )
    op.create_index("ix_wordpress_media_mappings_site_id", "wordpress_media_mappings", ["site_id"])
    op.create_index(
        "ix_wordpress_media_mappings_media_asset_id",
        "wordpress_media_mappings",
        ["media_asset_id"],
    )

    # 4. media_processing_jobs & media_processing_dispatch
    op.create_table(
        "media_processing_jobs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("media_asset_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["media_asset_id", "tenant_id"],
            ["media_assets.id", "media_assets.tenant_id"],
            name="fk_media_proc_jobs_asset_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_media_proc_jobs_id_tenant"),
    )
    op.create_index("ix_media_processing_jobs_tenant_id", "media_processing_jobs", ["tenant_id"])
    op.create_index(
        "ix_media_processing_jobs_media_asset_id", "media_processing_jobs", ["media_asset_id"]
    )

    op.create_table(
        "media_processing_dispatch",
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["media_processing_jobs.id", "media_processing_jobs.tenant_id"],
            name="fk_media_proc_dispatch_job_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("job_id"),
    )
    op.create_index(
        "ix_media_processing_dispatch_tenant_id", "media_processing_dispatch", ["tenant_id"]
    )
    op.create_index(
        "ix_media_proc_dispatch_due",
        "media_processing_dispatch",
        ["status", "available_at", "lease_expires_at"],
    )

    # 5. wordpress_media_sync_jobs & wordpress_media_sync_dispatch
    op.create_table(
        "wordpress_media_sync_jobs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("media_asset_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("fencing_token", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_attempts", sa.Integer(), nullable=False, server_default="3"),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by", sa.String(length=128), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("wp_media_id", sa.String(length=64), nullable=True),
        sa.Column("error_code", sa.String(length=64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wp_media_sync_jobs_site_tenant",
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["media_asset_id", "tenant_id"],
            ["media_assets.id", "media_assets.tenant_id"],
            name="fk_wp_media_sync_jobs_asset_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_wp_media_sync_jobs_id_tenant"),
    )
    op.create_index(
        "ix_wordpress_media_sync_jobs_tenant_id", "wordpress_media_sync_jobs", ["tenant_id"]
    )
    op.create_index(
        "ix_wordpress_media_sync_jobs_site_id", "wordpress_media_sync_jobs", ["site_id"]
    )
    op.create_index(
        "ix_wordpress_media_sync_jobs_media_asset_id",
        "wordpress_media_sync_jobs",
        ["media_asset_id"],
    )

    op.create_table(
        "wordpress_media_sync_dispatch",
        sa.Column("job_id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False, server_default="queued"),
        sa.Column("available_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["wordpress_media_sync_jobs.id", "wordpress_media_sync_jobs.tenant_id"],
            name="fk_wp_media_sync_dispatch_job_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("job_id"),
    )
    op.create_index(
        "ix_wordpress_media_sync_dispatch_tenant_id",
        "wordpress_media_sync_dispatch",
        ["tenant_id"],
    )
    op.create_index(
        "ix_wp_media_sync_dispatch_due",
        "wordpress_media_sync_dispatch",
        ["status", "available_at", "lease_expires_at"],
    )

    # 6. media_audit_events (append-only)
    op.create_table(
        "media_audit_events",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("media_asset_id", sa.String(length=64), nullable=False),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("action", sa.String(length=64), nullable=False),
        sa.Column("details_json", json_type, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["media_asset_id", "tenant_id"],
            ["media_assets.id", "media_assets.tenant_id"],
            name="fk_media_audit_asset_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_media_audit_events_tenant_id", "media_audit_events", ["tenant_id"])
    op.create_index(
        "ix_media_audit_events_media_asset_id", "media_audit_events", ["media_asset_id"]
    )

    # RLS on all 6 tenant-scoped tables (dispatch tables remain non-RLS control-plane outboxes)
    tenant_tables = (
        "media_assets",
        "media_asset_usages",
        "wordpress_media_mappings",
        "media_processing_jobs",
        "wordpress_media_sync_jobs",
        "media_audit_events",
    )
    for tbl in tenant_tables:
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} FORCE ROW LEVEL SECURITY;")
        op.execute(
            f"""
            CREATE POLICY {tbl}_tenant_isolation ON {tbl}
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
                GRANT SELECT, INSERT, UPDATE, DELETE ON media_assets TO icpe_app_runtime;
                GRANT SELECT, INSERT, UPDATE, DELETE ON media_asset_usages TO icpe_app_runtime;
                GRANT SELECT, INSERT, UPDATE, DELETE
                    ON wordpress_media_mappings TO icpe_app_runtime;
                GRANT SELECT, INSERT, UPDATE
                    ON media_processing_jobs TO icpe_app_runtime;
                GRANT SELECT, INSERT, UPDATE, DELETE
                    ON media_processing_dispatch TO icpe_app_runtime;
                GRANT SELECT, INSERT, UPDATE
                    ON wordpress_media_sync_jobs TO icpe_app_runtime;
                GRANT SELECT, INSERT, UPDATE, DELETE
                    ON wordpress_media_sync_dispatch TO icpe_app_runtime;
                GRANT SELECT, INSERT ON media_audit_events TO icpe_app_runtime;
            END IF;
            IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                GRANT SELECT ON media_assets TO icpe_mcp_readonly;
                GRANT SELECT ON media_asset_usages TO icpe_mcp_readonly;
                GRANT SELECT ON wordpress_media_mappings TO icpe_mcp_readonly;
                GRANT SELECT ON media_processing_jobs TO icpe_mcp_readonly;
                GRANT SELECT ON wordpress_media_sync_jobs TO icpe_mcp_readonly;
                GRANT SELECT ON media_audit_events TO icpe_mcp_readonly;
            END IF;
        END $$;
        """
    )


def downgrade() -> None:
    all_tables = (
        "media_audit_events",
        "wordpress_media_sync_dispatch",
        "wordpress_media_sync_jobs",
        "media_processing_dispatch",
        "media_processing_jobs",
        "wordpress_media_mappings",
        "media_asset_usages",
        "media_assets",
    )
    for tbl in all_tables:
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
        "media_audit_events",
        "wordpress_media_sync_jobs",
        "media_processing_jobs",
        "wordpress_media_mappings",
        "media_asset_usages",
        "media_assets",
    ):
        op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
        op.execute(f"ALTER TABLE {tbl} NO FORCE ROW LEVEL SECURITY;")
        op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_index("ix_media_audit_events_media_asset_id", table_name="media_audit_events")
    op.drop_index("ix_media_audit_events_tenant_id", table_name="media_audit_events")
    op.drop_table("media_audit_events")

    op.drop_index("ix_wp_media_sync_dispatch_due", table_name="wordpress_media_sync_dispatch")
    op.drop_index(
        "ix_wordpress_media_sync_dispatch_tenant_id",
        table_name="wordpress_media_sync_dispatch",
    )
    op.drop_table("wordpress_media_sync_dispatch")

    op.drop_index(
        "ix_wordpress_media_sync_jobs_media_asset_id", table_name="wordpress_media_sync_jobs"
    )
    op.drop_index("ix_wordpress_media_sync_jobs_site_id", table_name="wordpress_media_sync_jobs")
    op.drop_index("ix_wordpress_media_sync_jobs_tenant_id", table_name="wordpress_media_sync_jobs")
    op.drop_table("wordpress_media_sync_jobs")

    op.drop_index("ix_media_proc_dispatch_due", table_name="media_processing_dispatch")
    op.drop_index("ix_media_processing_dispatch_tenant_id", table_name="media_processing_dispatch")
    op.drop_table("media_processing_dispatch")

    op.drop_index("ix_media_processing_jobs_media_asset_id", table_name="media_processing_jobs")
    op.drop_index("ix_media_processing_jobs_tenant_id", table_name="media_processing_jobs")
    op.drop_table("media_processing_jobs")

    op.drop_index(
        "ix_wordpress_media_mappings_media_asset_id", table_name="wordpress_media_mappings"
    )
    op.drop_index("ix_wordpress_media_mappings_site_id", table_name="wordpress_media_mappings")
    op.drop_index("ix_wordpress_media_mappings_tenant_id", table_name="wordpress_media_mappings")
    op.drop_table("wordpress_media_mappings")

    op.drop_index("ix_media_asset_usages_article_id", table_name="media_asset_usages")
    op.drop_index("ix_media_asset_usages_project_id", table_name="media_asset_usages")
    op.drop_index("ix_media_asset_usages_media_asset_id", table_name="media_asset_usages")
    op.drop_index("ix_media_asset_usages_tenant_id", table_name="media_asset_usages")
    op.drop_table("media_asset_usages")

    op.drop_index("uq_media_assets_tenant_sha256_active", table_name="media_assets")
    op.drop_index("ix_media_assets_sha256_original", table_name="media_assets")
    op.drop_index("ix_media_assets_site_id", table_name="media_assets")
    op.drop_index("ix_media_assets_tenant_id", table_name="media_assets")
    op.drop_table("media_assets")

"""Separate canonical WordPress media objects from per-asset mappings for safe SHA-256 dedup.

Revision ID: 0012_cp05_wp_media_objects
Revises: 0011_cp05_media_derived_bytes
Create Date: 2026-12-07 15:40:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0012_cp05_wp_media_objects"
down_revision = "0011_cp05_media_derived_bytes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "wordpress_media_objects",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("site_id", sa.String(length=64), nullable=False),
        sa.Column("sha256_uploaded", sa.String(length=64), nullable=False),
        sa.Column("wp_media_id", sa.String(length=64), nullable=True),
        sa.Column("wp_source_url", sa.Text(), nullable=True),
        sa.Column("wp_mime_type", sa.String(length=64), nullable=True),
        sa.Column("sync_status", sa.String(length=32), nullable=False, server_default="pending"),
        sa.Column("claiming_job_id", sa.String(length=64), nullable=True),
        sa.Column("claiming_fencing_token", sa.BigInteger(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("last_synced_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wp_media_objects_site_tenant",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "tenant_id", name="uq_wp_media_objects_id_tenant"),
        sa.UniqueConstraint(
            "tenant_id",
            "site_id",
            "sha256_uploaded",
            name="uq_wp_media_objects_tenant_site_sha256",
        ),
    )
    op.create_index(
        "ix_wordpress_media_objects_tenant_id", "wordpress_media_objects", ["tenant_id"]
    )
    op.create_index("ix_wordpress_media_objects_site_id", "wordpress_media_objects", ["site_id"])

    op.drop_constraint(
        "uq_wp_media_mappings_tenant_site_sha256",
        "wordpress_media_mappings",
        type_="unique",
    )
    op.create_index(
        "ix_wordpress_media_mappings_tenant_site_sha256",
        "wordpress_media_mappings",
        ["tenant_id", "site_id", "sha256_uploaded"],
    )
    op.add_column(
        "wordpress_media_mappings",
        sa.Column("wp_media_object_id", sa.String(length=64), nullable=True),
    )
    op.create_foreign_key(
        "fk_wp_media_mappings_object_tenant",
        "wordpress_media_mappings",
        "wordpress_media_objects",
        ["wp_media_object_id", "tenant_id"],
        ["id", "tenant_id"],
        ondelete="NO ACTION",
    )
    op.create_index(
        "ix_wordpress_media_mappings_wp_media_object_id",
        "wordpress_media_mappings",
        ["wp_media_object_id"],
    )

    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            """
            INSERT INTO wordpress_media_objects (
                id,
                tenant_id,
                site_id,
                sha256_uploaded,
                wp_media_id,
                wp_source_url,
                wp_mime_type,
                sync_status,
                last_error,
                last_synced_at,
                created_at,
                updated_at
            )
            SELECT
                'wmo_' || substr(md5(id || ':' || sha256_uploaded), 1, 24),
                tenant_id,
                site_id,
                sha256_uploaded,
                wp_media_id,
                wp_source_url,
                wp_mime_type,
                sync_status,
                last_error,
                last_synced_at,
                created_at,
                updated_at
            FROM wordpress_media_mappings
            ON CONFLICT (tenant_id, site_id, sha256_uploaded) DO NOTHING;
            """
        )
        op.execute(
            """
            UPDATE wordpress_media_mappings AS m
            SET wp_media_object_id = o.id
            FROM wordpress_media_objects AS o
            WHERE o.tenant_id = m.tenant_id
              AND o.site_id = m.site_id
              AND o.sha256_uploaded = m.sha256_uploaded
              AND m.wp_media_object_id IS NULL;
            """
        )

        op.execute("ALTER TABLE wordpress_media_objects ENABLE ROW LEVEL SECURITY;")
        op.execute("ALTER TABLE wordpress_media_objects FORCE ROW LEVEL SECURITY;")
        op.execute(
            """
            CREATE POLICY wordpress_media_objects_tenant_isolation ON wordpress_media_objects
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
                        ON wordpress_media_objects TO icpe_app_runtime;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_mcp_readonly') THEN
                    GRANT SELECT ON wordpress_media_objects TO icpe_mcp_readonly;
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
                    REVOKE ALL ON wordpress_media_objects FROM icpe_mcp_readonly;
                END IF;
                IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_app_runtime') THEN
                    REVOKE ALL ON wordpress_media_objects FROM icpe_app_runtime;
                END IF;
            END $$;
            """
        )
        op.execute(
            "DROP POLICY IF EXISTS wordpress_media_objects_tenant_isolation "
            "ON wordpress_media_objects;"
        )
        op.execute("ALTER TABLE wordpress_media_objects NO FORCE ROW LEVEL SECURITY;")
        op.execute("ALTER TABLE wordpress_media_objects DISABLE ROW LEVEL SECURITY;")

    op.drop_index(
        "ix_wordpress_media_mappings_wp_media_object_id",
        table_name="wordpress_media_mappings",
    )
    op.drop_constraint(
        "fk_wp_media_mappings_object_tenant",
        "wordpress_media_mappings",
        type_="foreignkey",
    )
    op.drop_column("wordpress_media_mappings", "wp_media_object_id")
    op.drop_index(
        "ix_wordpress_media_mappings_tenant_site_sha256",
        table_name="wordpress_media_mappings",
    )
    op.create_unique_constraint(
        "uq_wp_media_mappings_tenant_site_sha256",
        "wordpress_media_mappings",
        ["tenant_id", "site_id", "sha256_uploaded"],
    )

    op.drop_index("ix_wordpress_media_objects_site_id", table_name="wordpress_media_objects")
    op.drop_index("ix_wordpress_media_objects_tenant_id", table_name="wordpress_media_objects")
    op.drop_table("wordpress_media_objects")

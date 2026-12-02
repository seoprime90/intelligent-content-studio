"""Enforce tenant-aware composite foreign keys and immutable brief version uniqueness.

Revision ID: 0006_cp01_composite_fks
Revises: 0005_content_projects_and_briefs
Create Date: 2026-12-02 16:35:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_cp01_composite_fks"
down_revision = "0005_content_projects_and_briefs"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Parent composite unique constraints required for composite FKs
    op.create_unique_constraint("uq_sites_id_tenant", "sites", ["id", "tenant_id"])
    op.create_unique_constraint(
        "uq_keywords_id_tenant_site", "keywords", ["id", "tenant_id", "site_id"]
    )
    op.create_unique_constraint(
        "uq_content_projects_id_tenant", "content_projects", ["id", "tenant_id"]
    )
    op.create_unique_constraint(
        "uq_content_projects_id_tenant_site",
        "content_projects",
        ["id", "tenant_id", "site_id"],
    )
    op.create_unique_constraint(
        "uq_content_briefs_id_project_tenant",
        "content_briefs",
        ["id", "project_id", "tenant_id"],
    )
    op.create_unique_constraint(
        "uq_content_briefs_project_version",
        "content_briefs",
        ["project_id", "version"],
    )

    # 2. Add site_id to content_project_keywords and backfill from content_projects
    op.add_column(
        "content_project_keywords",
        sa.Column("site_id", sa.String(length=64), nullable=True),
    )
    op.execute(
        """
        UPDATE content_project_keywords AS cpk
        SET site_id = cp.site_id
        FROM content_projects AS cp
        WHERE cpk.project_id = cp.id
        """
    )
    op.alter_column("content_project_keywords", "site_id", nullable=False)
    op.create_index(
        "ix_content_project_keywords_site_id",
        "content_project_keywords",
        ["site_id"],
    )
    op.create_foreign_key(
        "fk_content_project_keywords_site_id",
        "content_project_keywords",
        "sites",
        ["site_id"],
        ["id"],
        ondelete="CASCADE",
    )

    # 3. Tenant-consistent composite foreign keys
    op.create_foreign_key(
        "fk_content_projects_site_tenant",
        "content_projects",
        "sites",
        ["site_id", "tenant_id"],
        ["id", "tenant_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_cpk_project_tenant_site",
        "content_project_keywords",
        "content_projects",
        ["project_id", "tenant_id", "site_id"],
        ["id", "tenant_id", "site_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_cpk_keyword_tenant_site",
        "content_project_keywords",
        "keywords",
        ["keyword_id", "tenant_id", "site_id"],
        ["id", "tenant_id", "site_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_content_briefs_project_tenant_site",
        "content_briefs",
        "content_projects",
        ["project_id", "tenant_id", "site_id"],
        ["id", "tenant_id", "site_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_content_briefs_site_tenant",
        "content_briefs",
        "sites",
        ["site_id", "tenant_id"],
        ["id", "tenant_id"],
        ondelete="CASCADE",
    )
    op.create_foreign_key(
        "fk_content_projects_approved_brief",
        "content_projects",
        "content_briefs",
        ["approved_brief_id", "id", "tenant_id"],
        ["id", "project_id", "tenant_id"],
    )


def downgrade() -> None:
    op.drop_constraint("fk_content_projects_approved_brief", "content_projects", type_="foreignkey")
    op.drop_constraint("fk_content_briefs_site_tenant", "content_briefs", type_="foreignkey")
    op.drop_constraint(
        "fk_content_briefs_project_tenant_site", "content_briefs", type_="foreignkey"
    )
    op.drop_constraint("fk_cpk_keyword_tenant_site", "content_project_keywords", type_="foreignkey")
    op.drop_constraint("fk_cpk_project_tenant_site", "content_project_keywords", type_="foreignkey")
    op.drop_constraint("fk_content_projects_site_tenant", "content_projects", type_="foreignkey")

    op.drop_constraint(
        "fk_content_project_keywords_site_id", "content_project_keywords", type_="foreignkey"
    )
    op.drop_index("ix_content_project_keywords_site_id", table_name="content_project_keywords")
    op.drop_column("content_project_keywords", "site_id")

    op.drop_constraint("uq_content_briefs_project_version", "content_briefs", type_="unique")
    op.drop_constraint("uq_content_briefs_id_project_tenant", "content_briefs", type_="unique")
    op.drop_constraint("uq_content_projects_id_tenant_site", "content_projects", type_="unique")
    op.drop_constraint("uq_content_projects_id_tenant", "content_projects", type_="unique")
    op.drop_constraint("uq_keywords_id_tenant_site", "keywords", type_="unique")
    op.drop_constraint("uq_sites_id_tenant", "sites", type_="unique")

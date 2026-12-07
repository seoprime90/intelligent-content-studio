"""Add derived_byte_size to media_assets for canonical + derived byte quota accounting.

Revision ID: 0011_cp05_media_derived_bytes
Revises: 0010_cp05_media_library
Create Date: 2026-12-07 02:00:00
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0011_cp05_media_derived_bytes"
down_revision = "0010_cp05_media_library"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "media_assets",
        sa.Column("derived_byte_size", sa.BigInteger(), nullable=False, server_default="0"),
    )
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            """
            UPDATE media_assets
            SET derived_byte_size = (
                COALESCE(NULLIF(variants_json->'web'->>'bytes', '')::bigint, 0)
                + COALESCE(NULLIF(variants_json->'thumb'->>'bytes', '')::bigint, 0)
            )
            WHERE variants_json IS NOT NULL
              AND (variants_json ? 'web' OR variants_json ? 'thumb');
            """
        )


def downgrade() -> None:
    op.drop_column("media_assets", "derived_byte_size")

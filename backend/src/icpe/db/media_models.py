"""SQLAlchemy ORM models for CP-05 Media Library, MinIO storage, and media sync jobs."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from icpe.db.base import Base, JSONVariant, TenantScopedMixin, TimestampMixin, utcnow
from icpe.db.models import new_id


class MediaAsset(Base, TimestampMixin, TenantScopedMixin):
    """Canonical tenant-owned media asset backed by private MinIO object storage."""

    __tablename__ = "media_assets"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_media_assets_id_tenant"),
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_media_assets_site_tenant",
            ondelete="SET NULL (site_id)",
        ),
        Index(
            "uq_media_assets_tenant_sha256_active",
            "tenant_id",
            "sha256_original",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
            sqlite_where=text("deleted_at IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("med"))
    site_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    sha256_original: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(64), nullable=False)
    byte_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    derived_byte_size: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    width: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    height: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    storage_bucket: Mapped[str] = mapped_column(String(128), nullable=False)
    original_object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    variants_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    title: Mapped[str] = mapped_column(String(255), default="", nullable=False)
    alt_text: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    caption: Mapped[str] = mapped_column(Text, default="", nullable=False)
    category: Mapped[str] = mapped_column(String(128), default="general", nullable=False)
    tags_json: Mapped[list[str]] = mapped_column(JSONVariant, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="processing", nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MediaAssetUsage(Base, TimestampMixin, TenantScopedMixin):
    """Tracks references from Article revisions to canonical MediaAssets."""

    __tablename__ = "media_asset_usages"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "media_asset_id",
            "article_id",
            "article_version",
            "block_index",
            name="uq_media_asset_usages_ref",
        ),
        ForeignKeyConstraint(
            ["media_asset_id", "tenant_id"],
            ["media_assets.id", "media_assets.tenant_id"],
            name="fk_media_usages_asset_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["article_id", "project_id", "tenant_id"],
            ["articles.id", "articles.project_id", "articles.tenant_id"],
            name="fk_media_usages_article_project_tenant",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("mau"))
    media_asset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    project_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    article_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    article_version: Mapped[int] = mapped_column(Integer, nullable=False)
    block_index: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class WordPressMediaObject(Base, TimestampMixin, TenantScopedMixin):
    """Canonical WordPress Media Library object deduplicated by `(tenant_id, site_id, sha256)`."""

    __tablename__ = "wordpress_media_objects"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_wp_media_objects_id_tenant"),
        UniqueConstraint(
            "tenant_id",
            "site_id",
            "sha256_uploaded",
            name="uq_wp_media_objects_tenant_site_sha256",
        ),
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wp_media_objects_site_tenant",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wmo"))
    site_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sha256_uploaded: Mapped[str] = mapped_column(String(64), nullable=False)
    wp_media_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    wp_source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    wp_mime_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sync_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    claiming_job_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    claiming_fencing_token: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WordPressMediaMapping(Base, TimestampMixin, TenantScopedMixin):
    """Per-asset WordPress Media Library mapping referencing a canonical `WordPressMediaObject`."""

    __tablename__ = "wordpress_media_mappings"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "site_id",
            "media_asset_id",
            name="uq_wp_media_mappings_tenant_site_asset",
        ),
        Index(
            "ix_wordpress_media_mappings_tenant_site_sha256",
            "tenant_id",
            "site_id",
            "sha256_uploaded",
        ),
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wp_media_mappings_site_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["media_asset_id", "tenant_id"],
            ["media_assets.id", "media_assets.tenant_id"],
            name="fk_wp_media_mappings_asset_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["wp_media_object_id", "tenant_id"],
            ["wordpress_media_objects.id", "wordpress_media_objects.tenant_id"],
            name="fk_wp_media_mappings_object_tenant",
            ondelete="NO ACTION",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wmm"))
    site_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    media_asset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    wp_media_object_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    sha256_uploaded: Mapped[str] = mapped_column(String(64), nullable=False)
    wp_media_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    wp_source_url: Mapped[str | None] = mapped_column(Text, nullable=True)
    wp_mime_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    sync_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MediaProcessingJob(Base, TimestampMixin, TenantScopedMixin):
    """Tenant-scoped image-processing job queue (EXIF strip, WebP/thumb generation)."""

    __tablename__ = "media_processing_jobs"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_media_proc_jobs_id_tenant"),
        ForeignKeyConstraint(
            ["media_asset_id", "tenant_id"],
            ["media_assets.id", "media_assets.tenant_id"],
            name="fk_media_proc_jobs_asset_tenant",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("mpj"))
    media_asset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    fencing_token: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MediaProcessingDispatch(Base):
    """Global non-sensitive outbox index for `media_processing_jobs`."""

    __tablename__ = "media_processing_dispatch"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["media_processing_jobs.id", "media_processing_jobs.tenant_id"],
            name="fk_media_proc_dispatch_job_tenant",
            ondelete="CASCADE",
        ),
        Index("ix_media_proc_dispatch_due", "status", "available_at", "lease_expires_at"),
    )

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class WordPressMediaSyncJob(Base, TimestampMixin, TenantScopedMixin):
    """Tenant-scoped WordPress media upload job queue (logically separate from draft sync)."""

    __tablename__ = "wordpress_media_sync_jobs"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_wp_media_sync_jobs_id_tenant"),
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wp_media_sync_jobs_site_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["media_asset_id", "tenant_id"],
            ["media_assets.id", "media_assets.tenant_id"],
            name="fk_wp_media_sync_jobs_asset_tenant",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wmj"))
    site_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    media_asset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    fencing_token: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    wp_media_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WordPressMediaSyncDispatch(Base):
    """Global non-sensitive outbox index for `wordpress_media_sync_jobs`."""

    __tablename__ = "wordpress_media_sync_dispatch"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["wordpress_media_sync_jobs.id", "wordpress_media_sync_jobs.tenant_id"],
            name="fk_wp_media_sync_dispatch_job_tenant",
            ondelete="CASCADE",
        ),
        Index("ix_wp_media_sync_dispatch_due", "status", "available_at", "lease_expires_at"),
    )

    job_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class MediaAuditEvent(Base, TenantScopedMixin):
    """Append-only audit log preserved across permanent asset purges."""

    __tablename__ = "media_audit_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_media_audit_tenant",
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("mae"))
    media_asset_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

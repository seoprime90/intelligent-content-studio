"""SQLAlchemy ORM models for CP-04 WordPress capabilities, mappings, sync jobs, and dispatch."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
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


class WordPressSiteCapability(Base, TimestampMixin, TenantScopedMixin):
    """Cached read-only WordPress & Rank Math capability discovery per site."""

    __tablename__ = "wordpress_site_capabilities"
    __table_args__ = (
        UniqueConstraint("site_id", name="uq_wp_capabilities_site"),
        UniqueConstraint("site_id", "tenant_id", name="uq_wp_capabilities_site_tenant"),
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wp_capabilities_site_tenant",
            ondelete="CASCADE",
        ),
        CheckConstraint(
            "rankmath_advertised_mode IN ('rest_meta', 'rankmath_api', 'none')",
            name="ck_wp_capabilities_rankmath_mode",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wpc"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    wp_version: Mapped[str | None] = mapped_column(String(64), nullable=True)
    rest_api_available: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    gutenberg_supported: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    post_types_json: Mapped[list[Any]] = mapped_column(JSONVariant, default=list, nullable=False)
    categories_json: Mapped[list[Any]] = mapped_column(JSONVariant, default=list, nullable=False)
    tags_json: Mapped[list[Any]] = mapped_column(JSONVariant, default=list, nullable=False)
    media_upload_supported: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    rankmath_detected: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    rankmath_advertised_mode: Mapped[str] = mapped_column(
        String(32), default="none", nullable=False
    )
    rankmath_write_verified: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    icpe_correlation_meta_advertised: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    icpe_correlation_meta_verified: Mapped[bool] = mapped_column(
        Boolean, default=False, nullable=False
    )
    discovered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WordPressPostMapping(Base, TimestampMixin, TenantScopedMixin):
    """Tracks the 1:1 draft-only mapping between an ICPE project and a WordPress post."""

    __tablename__ = "wordpress_post_mappings"
    __table_args__ = (
        UniqueConstraint("site_id", "wp_post_id", name="uq_wp_mappings_site_post"),
        UniqueConstraint("project_id", "site_id", name="uq_wp_mappings_project_site"),
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wp_mappings_site_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["project_id", "tenant_id", "site_id"],
            ["content_projects.id", "content_projects.tenant_id", "content_projects.site_id"],
            name="fk_wp_mappings_project_tenant_site",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["article_id", "project_id", "tenant_id"],
            ["articles.id", "articles.project_id", "articles.tenant_id"],
            name="fk_wp_mappings_article_project_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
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
        CheckConstraint("requested_status = 'draft'", name="ck_wp_mappings_draft_only"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wpm"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("content_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    article_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("articles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    article_version: Mapped[int] = mapped_column(Integer, nullable=False)
    seo_enrichment_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("article_seo_enrichments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    seo_version: Mapped[int] = mapped_column(Integer, nullable=False)
    remote_modified_gmt: Mapped[str | None] = mapped_column(String(64), nullable=True)
    wp_post_id: Mapped[str] = mapped_column(String(64), nullable=False)
    wp_post_type: Mapped[str] = mapped_column(String(64), default="post", nullable=False)
    requested_status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    remote_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    wp_edit_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    wp_preview_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    sync_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    seo_sync_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WordPressSyncJob(Base, TimestampMixin, TenantScopedMixin):
    """Durable PostgreSQL state machine for WordPress draft creation and SEO sync jobs."""

    __tablename__ = "wordpress_sync_jobs"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_wp_sync_jobs_id_tenant"),
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_wp_sync_jobs_tenant_idempotency"),
        Index(
            "uq_wp_sync_one_active_per_project",
            "project_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running')"),
        ),
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wp_jobs_site_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["project_id", "tenant_id", "site_id"],
            ["content_projects.id", "content_projects.tenant_id", "content_projects.site_id"],
            name="fk_wp_jobs_project_tenant_site",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["article_id", "project_id", "tenant_id"],
            ["articles.id", "articles.project_id", "articles.tenant_id"],
            name="fk_wp_jobs_article_project_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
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
        CheckConstraint("requested_status = 'draft'", name="ck_wp_jobs_draft_only"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wpj"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("content_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    article_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("articles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    article_version: Mapped[int] = mapped_column(Integer, nullable=False)
    seo_enrichment_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("article_seo_enrichments.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    seo_version: Mapped[int] = mapped_column(Integer, nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    job_type: Mapped[str] = mapped_column(String(32), nullable=False)
    requested_status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    fencing_token: Mapped[int] = mapped_column(BigInteger, default=0, nullable=False)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempt_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    max_attempts: Mapped[int] = mapped_column(Integer, default=4, nullable=False)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    wp_post_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WordPressSyncEvent(Base, TenantScopedMixin):
    """Append-only audit log for WordPress sync job execution steps."""

    __tablename__ = "wordpress_sync_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["wordpress_sync_jobs.id", "wordpress_sync_jobs.tenant_id"],
            name="fk_wp_events_job_tenant",
            ondelete="CASCADE",
        ),
        Index("ix_wp_sync_events_tenant_job", "tenant_id", "job_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wpe"))
    job_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("wordpress_sync_jobs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    step: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class WordPressSyncDispatch(Base):
    """Global non-sensitive control-plane dispatch index (explicit RLS exception)."""

    __tablename__ = "wordpress_sync_dispatch"
    __table_args__ = (
        ForeignKeyConstraint(
            ["job_id", "tenant_id"],
            ["wordpress_sync_jobs.id", "wordpress_sync_jobs.tenant_id"],
            name="fk_wp_dispatch_job_tenant",
            ondelete="CASCADE",
        ),
        CheckConstraint("status IN ('queued', 'running', 'done')", name="ck_wp_dispatch_status"),
        Index("ix_wp_dispatch_due", "status", "available_at"),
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

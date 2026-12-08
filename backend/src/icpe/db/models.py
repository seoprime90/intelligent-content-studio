"""Normalized PostgreSQL ORM models for ICPE SEO Intelligence."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from icpe.db.base import Base, JSONVariant, TenantScopedMixin, TimestampMixin, utcnow

if TYPE_CHECKING:
    from icpe.db.auth_models import RefreshToken, TenantInvitation, TenantMembership


def new_id(prefix: str = "") -> str:
    uid = uuid.uuid4().hex[:16]
    return f"{prefix}_{uid}" if prefix else uid


class Tenant(Base, TimestampMixin):
    __tablename__ = "tenants"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)

    sites: Mapped[list[Site]] = relationship(back_populates="tenant", cascade="all, delete-orphan")
    memberships: Mapped[list[TenantMembership]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan"
    )
    refresh_tokens: Mapped[list[RefreshToken]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan", passive_deletes=True
    )
    invitations: Mapped[list[TenantInvitation]] = relationship(
        back_populates="tenant", cascade="all, delete-orphan"
    )


class TenantSettings(Base, TimestampMixin, TenantScopedMixin):
    """Per-tenant workspace profile and content defaults (CP-06)."""

    __tablename__ = "tenant_settings"
    __table_args__ = (
        UniqueConstraint("tenant_id", name="uq_tenant_settings_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id"],
            ["tenants.id"],
            name="fk_tenant_settings_tenant_id",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["default_site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_tenant_settings_default_site_tenant",
            ondelete="SET NULL (default_site_id)",
        ),
        CheckConstraint(
            "default_locale IN ('fa-IR', 'en-US')",
            name="ck_tenant_settings_default_locale",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("tset"))
    workspace_display_name: Mapped[str | None] = mapped_column(String(120), nullable=True)
    default_locale: Mapped[str] = mapped_column(
        String(16), default="fa-IR", server_default="fa-IR", nullable=False
    )
    default_tone: Mapped[str] = mapped_column(
        String(32), default="professional", server_default="professional", nullable=False
    )
    default_site_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)


class Site(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "sites"
    __table_args__ = (
        UniqueConstraint("tenant_id", "domain", name="uq_sites_tenant_domain"),
        UniqueConstraint("id", "tenant_id", name="uq_sites_id_tenant"),
        Index("ix_sites_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("site"))
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    base_url: Mapped[str] = mapped_column(String(500), nullable=False)
    cms_type: Mapped[str] = mapped_column(String(32), default="wordpress", nullable=False)
    language: Mapped[str] = mapped_column(String(16), default="fa", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="active", nullable=False)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    tenant: Mapped[Tenant] = relationship(back_populates="sites")
    integrations: Mapped[list[SiteIntegration]] = relationship(
        back_populates="site", cascade="all, delete-orphan"
    )
    pages: Mapped[list[ContentPage]] = relationship(
        back_populates="site", cascade="all, delete-orphan"
    )


class SiteIntegration(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "site_integrations"
    __table_args__ = (
        UniqueConstraint("site_id", "provider", name="uq_site_integrations_site_provider"),
        Index("ix_site_integrations_tenant_site", "tenant_id", "site_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("int"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="not_connected", nullable=False)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    encrypted_credentials: Mapped[str] = mapped_column(Text, default="", nullable=False)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)

    site: Mapped[Site] = relationship(back_populates="integrations")


class ContentPage(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "content_pages"
    __table_args__ = (
        UniqueConstraint(
            "site_id", "content_type", "external_id", name="uq_content_pages_site_ext"
        ),
        UniqueConstraint("site_id", "url", name="uq_content_pages_site_url"),
        Index("ix_content_pages_tenant_site_status", "tenant_id", "site_id", "wp_status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("pg"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    external_id: Mapped[str] = mapped_column(String(128), nullable=False)
    content_type: Mapped[str] = mapped_column(String(32), default="post", nullable=False)
    wp_status: Mapped[str] = mapped_column(String(32), default="publish", nullable=False)
    url: Mapped[str] = mapped_column(String(1000), nullable=False)
    canonical_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    slug: Mapped[str] = mapped_column(String(500), nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    meta_description: Mapped[str | None] = mapped_column(Text, nullable=True)
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    categories_json: Mapped[list[Any]] = mapped_column(JSONVariant, default=list, nullable=False)
    tags_json: Mapped[list[Any]] = mapped_column(JSONVariant, default=list, nullable=False)
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    modified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    focus_keyword: Mapped[str | None] = mapped_column(String(300), nullable=True)
    rank_math_meta_json: Mapped[dict[str, Any]] = mapped_column(
        JSONVariant, default=dict, nullable=False
    )
    rankmath_source: Mapped[str] = mapped_column(String(32), default="none", nullable=False)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    last_synced_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    site: Mapped[Site] = relationship(back_populates="pages")
    keyword_links: Mapped[list[PageKeyword]] = relationship(
        back_populates="page", cascade="all, delete-orphan"
    )


class KeywordSource(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "keyword_sources"
    __table_args__ = (
        UniqueConstraint("site_id", "provider", name="uq_keyword_sources_site_provider"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("src"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class TopicCluster(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "topic_clusters"
    __table_args__ = (Index("ix_topic_clusters_tenant_site", "tenant_id", "site_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("cl"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    primary_topic: Mapped[str] = mapped_column(String(255), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="suggested", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), default="heuristic", nullable=False)

    keywords: Mapped[list[Keyword]] = relationship(back_populates="cluster")


class Keyword(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "keywords"
    __table_args__ = (
        UniqueConstraint("site_id", "normalized_keyword", name="uq_keywords_site_normalized"),
        UniqueConstraint("id", "tenant_id", "site_id", name="uq_keywords_id_tenant_site"),
        Index("ix_keywords_tenant_site_status", "tenant_id", "site_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("kw"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    normalized_keyword: Mapped[str] = mapped_column(String(400), nullable=False)
    display_keyword: Mapped[str] = mapped_column(String(400), nullable=False)
    source_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("keyword_sources.id", ondelete="SET NULL"), nullable=True
    )
    source_name: Mapped[str] = mapped_column(String(64), default="manual", nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="tracked", nullable=False)
    opportunity_score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    opportunity_breakdown_json: Mapped[dict[str, Any]] = mapped_column(
        JSONVariant, default=dict, nullable=False
    )
    # GSC does not provide search volume; stays NULL unless an external volume provider supplies it.
    search_volume_value: Mapped[int | None] = mapped_column(Integer, nullable=True)
    search_volume_source: Mapped[str | None] = mapped_column(String(64), nullable=True)
    cluster_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("topic_clusters.id", ondelete="SET NULL"), nullable=True, index=True
    )

    cluster: Mapped[TopicCluster | None] = relationship(back_populates="keywords")
    page_links: Mapped[list[PageKeyword]] = relationship(
        back_populates="keyword", cascade="all, delete-orphan"
    )
    metrics: Mapped[list[KeywordMetric]] = relationship(
        back_populates="keyword", cascade="all, delete-orphan"
    )


class PageKeyword(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "page_keywords"
    __table_args__ = (
        UniqueConstraint("page_id", "keyword_id", name="uq_page_keywords_pair"),
        Index(
            "uq_page_keywords_one_primary_per_page",
            "page_id",
            unique=True,
            sqlite_where=text("role = 'primary' AND review_status != 'rejected'"),
            postgresql_where=text("role = 'primary' AND review_status != 'rejected'"),
        ),
        Index("ix_page_keywords_tenant_site", "tenant_id", "site_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("pk"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    page_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("content_pages.id", ondelete="CASCADE"), nullable=False, index=True
    )
    keyword_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("keywords.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(32), default="secondary", nullable=False)
    source: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=1.0, nullable=False)
    review_status: Mapped[str] = mapped_column(String(32), default="suggested", nullable=False)
    reviewed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    page: Mapped[ContentPage] = relationship(back_populates="keyword_links")
    keyword: Mapped[Keyword] = relationship(back_populates="page_links")


class KeywordMetric(Base, TenantScopedMixin):
    __tablename__ = "keyword_metrics"
    __table_args__ = (
        Index(
            "uq_kw_metric_with_page",
            "site_id",
            "keyword_id",
            "page_id",
            "source",
            "metric_date",
            "period_start",
            "period_end",
            unique=True,
            sqlite_where=text("page_id IS NOT NULL"),
            postgresql_where=text("page_id IS NOT NULL"),
        ),
        Index(
            "uq_kw_metric_site_level",
            "site_id",
            "keyword_id",
            "source",
            "metric_date",
            "period_start",
            "period_end",
            unique=True,
            sqlite_where=text("page_id IS NULL"),
            postgresql_where=text("page_id IS NULL"),
        ),
        Index("ix_keyword_metrics_site_date", "tenant_id", "site_id", "metric_date"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("km"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    keyword_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("keywords.id", ondelete="CASCADE"), nullable=False, index=True
    )
    page_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("content_pages.id", ondelete="CASCADE"), nullable=True, index=True
    )
    source: Mapped[str] = mapped_column(String(32), default="gsc", nullable=False)
    metric_date: Mapped[date] = mapped_column(Date, nullable=False)
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    clicks: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    impressions: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    ctr: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    avg_position: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    keyword: Mapped[Keyword] = relationship(back_populates="metrics")


class SearchIntentRecord(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "search_intents"
    __table_args__ = (
        UniqueConstraint(
            "site_id", "target_type", "target_id", name="uq_search_intents_site_target"
        ),
        Index("ix_search_intents_tenant_site", "tenant_id", "site_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("intnt"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[str] = mapped_column(String(64), nullable=False)
    suggested_intent: Mapped[str] = mapped_column(String(32), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    explanation: Mapped[str] = mapped_column(Text, default="", nullable=False)
    evidence_json: Mapped[list[Any]] = mapped_column(JSONVariant, default=list, nullable=False)
    source_type: Mapped[str] = mapped_column(String(32), default="heuristic", nullable=False)
    review_state: Mapped[str] = mapped_column(String(32), default="suggested", nullable=False)
    final_intent: Mapped[str] = mapped_column(String(32), nullable=False)
    override_note: Mapped[str | None] = mapped_column(Text, nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ClusterVersion(Base, TenantScopedMixin):
    __tablename__ = "cluster_versions"
    __table_args__ = (
        UniqueConstraint("site_id", "version", name="uq_cluster_versions_site_ver"),
        Index("ix_cluster_versions_tenant_site", "tenant_id", "site_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("cv"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    summary: Mapped[str] = mapped_column(String(500), nullable=False)
    snapshot_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    actor: Mapped[str] = mapped_column(String(128), default="system", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class SerpSnapshot(Base, TenantScopedMixin):
    __tablename__ = "serp_snapshots"
    __table_args__ = (Index("ix_serp_snapshots_site_kw", "tenant_id", "site_id", "keyword_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("serp"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    keyword_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("keywords.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    search_engine: Mapped[str] = mapped_column(String(32), default="google", nullable=False)
    locale: Mapped[str] = mapped_column(String(16), default="fa-IR", nullable=False)
    device: Mapped[str] = mapped_column(String(16), default="desktop", nullable=False)
    captured_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    top_results_json: Mapped[list[Any]] = mapped_column(JSONVariant, default=list, nullable=False)
    serp_features_json: Mapped[list[Any]] = mapped_column(JSONVariant, default=list, nullable=False)


class SyncJob(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "sync_jobs"
    __table_args__ = (Index("ix_sync_jobs_tenant_site_status", "tenant_id", "site_id", "status"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("job"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    job_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    period_start: Mapped[date | None] = mapped_column(Date, nullable=True)
    period_end: Mapped[date | None] = mapped_column(Date, nullable=True)
    triggered_by: Mapped[str] = mapped_column(String(128), default="manual", nullable=False)
    items_discovered: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    items_upserted: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    history_entries: Mapped[list[SyncHistory]] = relationship(
        back_populates="sync_job", cascade="all, delete-orphan"
    )


class SyncHistory(Base, TenantScopedMixin):
    __tablename__ = "sync_history"
    __table_args__ = (Index("ix_sync_history_tenant_site", "tenant_id", "site_id", "recorded_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("sh"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    sync_job_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sync_jobs.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    records_read: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    records_written: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

    sync_job: Mapped[SyncJob] = relationship(back_populates="history_entries")


class AnalysisResult(Base, TenantScopedMixin):
    __tablename__ = "analysis_results"
    __table_args__ = (
        Index("ix_analysis_results_site_type", "tenant_id", "site_id", "analysis_type"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("an"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    analysis_type: Mapped[str] = mapped_column(String(64), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(32), nullable=False)
    subject_id: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), default="medium", nullable=False)
    score: Mapped[float] = mapped_column(Float, default=0.0, nullable=False)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    evidence_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    source_basis: Mapped[str] = mapped_column(String(32), default="verified_data", nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class Recommendation(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "recommendations"
    __table_args__ = (
        Index("ix_recommendations_site_status", "tenant_id", "site_id", "approval_status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("rec"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    analysis_result_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("analysis_results.id", ondelete="SET NULL"), nullable=True
    )
    rec_type: Mapped[str] = mapped_column(String(64), nullable=False)
    target_keyword_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("keywords.id", ondelete="SET NULL"), nullable=True
    )
    target_page_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("content_pages.id", ondelete="SET NULL"), nullable=True
    )
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    rationale: Mapped[str] = mapped_column(Text, nullable=False)
    suggested_action_json: Mapped[dict[str, Any]] = mapped_column(
        JSONVariant, default=dict, nullable=False
    )
    origin: Mapped[str] = mapped_column(String(32), default="rule_engine", nullable=False)
    confidence: Mapped[float] = mapped_column(Float, default=0.5, nullable=False)
    approval_status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    approved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)


class DomainEvent(Base, TenantScopedMixin):
    __tablename__ = "domain_events"
    __table_args__ = (Index("ix_domain_events_site_type", "tenant_id", "site_id", "event_type"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("evt"))
    site_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=True, index=True
    )
    event_type: Mapped[str] = mapped_column(String(128), nullable=False)
    aggregate_type: Mapped[str] = mapped_column(String(64), nullable=False)
    aggregate_id: Mapped[str] = mapped_column(String(64), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    actor: Mapped[str] = mapped_column(String(128), default="system", nullable=False)
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class ContentProject(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "content_projects"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_content_projects_id_tenant"),
        UniqueConstraint("id", "tenant_id", "site_id", name="uq_content_projects_id_tenant_site"),
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_content_projects_site_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["approved_brief_id", "id", "tenant_id"],
            ["content_briefs.id", "content_briefs.project_id", "content_briefs.tenant_id"],
            name="fk_content_projects_approved_brief",
            use_alter=True,
        ),
        ForeignKeyConstraint(
            ["approved_article_id", "id", "tenant_id"],
            ["articles.id", "articles.project_id", "articles.tenant_id"],
            name="fk_content_projects_approved_article",
            use_alter=True,
        ),
        ForeignKeyConstraint(
            ["approved_seo_enrichment_id", "approved_article_id", "id", "tenant_id"],
            [
                "article_seo_enrichments.id",
                "article_seo_enrichments.article_id",
                "article_seo_enrichments.project_id",
                "article_seo_enrichments.tenant_id",
            ],
            name="fk_content_projects_approved_seo",
            use_alter=True,
        ),
        Index("ix_content_projects_tenant_site", "tenant_id", "site_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("proj"))
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    title: Mapped[str] = mapped_column(String(400), nullable=False)
    slug: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    language: Mapped[str] = mapped_column(String(16), default="fa", nullable=False)
    created_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    approved_brief_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_article_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    approved_seo_enrichment_id: Mapped[str | None] = mapped_column(String(64), nullable=True)

    keyword_links: Mapped[list[ContentProjectKeyword]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        foreign_keys="[ContentProjectKeyword.project_id]",
    )
    briefs: Mapped[list[ContentBrief]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        foreign_keys="[ContentBrief.project_id]",
    )
    articles: Mapped[list[Article]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
        foreign_keys="[Article.project_id]",
    )


class ContentProjectKeyword(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "content_project_keywords"
    __table_args__ = (
        UniqueConstraint("project_id", "keyword_id", name="uq_content_project_keyword"),
        ForeignKeyConstraint(
            ["project_id", "tenant_id", "site_id"],
            [
                "content_projects.id",
                "content_projects.tenant_id",
                "content_projects.site_id",
            ],
            name="fk_cpk_project_tenant_site",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["keyword_id", "tenant_id", "site_id"],
            ["keywords.id", "keywords.tenant_id", "keywords.site_id"],
            name="fk_cpk_keyword_tenant_site",
            ondelete="CASCADE",
        ),
        Index("ix_content_project_keywords_tenant_project", "tenant_id", "project_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("prjk"))
    project_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("content_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    keyword_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("keywords.id", ondelete="CASCADE"), nullable=False, index=True
    )
    role: Mapped[str] = mapped_column(String(32), default="secondary", nullable=False)

    project: Mapped[ContentProject] = relationship(
        back_populates="keyword_links", foreign_keys=[project_id]
    )
    keyword: Mapped[Keyword] = relationship(foreign_keys=[keyword_id])


class ContentBrief(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "content_briefs"
    __table_args__ = (
        UniqueConstraint(
            "id", "project_id", "tenant_id", name="uq_content_briefs_id_project_tenant"
        ),
        UniqueConstraint("project_id", "version", name="uq_content_briefs_project_version"),
        ForeignKeyConstraint(
            ["project_id", "tenant_id", "site_id"],
            [
                "content_projects.id",
                "content_projects.tenant_id",
                "content_projects.site_id",
            ],
            name="fk_content_briefs_project_tenant_site",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_content_briefs_site_tenant",
            ondelete="CASCADE",
        ),
        Index("ix_content_briefs_tenant_project", "tenant_id", "project_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("brf"))
    project_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("content_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    eligible_for_production: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    brief_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)

    ai_provider_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ai_model_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    ai_correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    measured_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    estimated_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    cost_basis: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)

    submitted_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    project: Mapped[ContentProject] = relationship(
        back_populates="briefs", foreign_keys=[project_id]
    )


class Article(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "articles"
    __table_args__ = (
        UniqueConstraint("id", "project_id", "tenant_id", name="uq_articles_id_project_tenant"),
        UniqueConstraint("project_id", "version", name="uq_articles_project_version"),
        ForeignKeyConstraint(
            ["project_id", "tenant_id", "site_id"],
            [
                "content_projects.id",
                "content_projects.tenant_id",
                "content_projects.site_id",
            ],
            name="fk_articles_project_tenant_site",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["brief_id", "project_id", "tenant_id"],
            [
                "content_briefs.id",
                "content_briefs.project_id",
                "content_briefs.tenant_id",
            ],
            name="fk_articles_brief_project_tenant",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_articles_site_tenant",
            ondelete="CASCADE",
        ),
        Index("ix_articles_tenant_project", "tenant_id", "project_id"),
        Index(
            "uq_articles_one_ready_per_project",
            "project_id",
            unique=True,
            postgresql_where=text("ready_for_handoff IS TRUE"),
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("art"))
    project_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("content_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    brief_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("content_briefs.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    ready_for_handoff: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    title: Mapped[str] = mapped_column(String(400), nullable=False)
    slug: Mapped[str | None] = mapped_column(String(255), nullable=True)
    excerpt: Mapped[str | None] = mapped_column(Text, nullable=True)
    language: Mapped[str] = mapped_column(String(16), default="fa", nullable=False)
    blocks_json: Mapped[list[Any]] = mapped_column(JSONVariant, default=list, nullable=False)
    serialized_html: Mapped[str] = mapped_column(Text, default="", nullable=False)
    word_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)

    ai_provider_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ai_model_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    ai_correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    measured_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    estimated_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    cost_basis: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)

    submitted_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    project: Mapped[ContentProject] = relationship(
        back_populates="articles", foreign_keys=[project_id]
    )
    seo_enrichments: Mapped[list[ArticleSeoEnrichment]] = relationship(
        back_populates="article",
        cascade="all, delete-orphan",
        foreign_keys="[ArticleSeoEnrichment.article_id]",
    )


class TrustedExternalSource(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "trusted_external_sources"
    __table_args__ = (
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_trusted_sources_site_tenant",
            ondelete="CASCADE",
        ),
        Index("ix_trusted_sources_tenant_site", "tenant_id", "site_id"),
        Index(
            "uq_trusted_sources_site_domain",
            "tenant_id",
            "site_id",
            "domain",
            unique=True,
            postgresql_where=text("site_id IS NOT NULL"),
        ),
        Index(
            "uq_trusted_sources_tenant_domain",
            "tenant_id",
            "domain",
            unique=True,
            postgresql_where=text("site_id IS NULL"),
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("tes"))
    site_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=True, index=True
    )
    domain: Mapped[str] = mapped_column(String(255), nullable=False)
    label: Mapped[str] = mapped_column(String(255), nullable=False)
    category: Mapped[str] = mapped_column(String(64), default="general", nullable=False)
    language: Mapped[str] = mapped_column(String(16), default="fa", nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)


class ArticleSeoEnrichment(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "article_seo_enrichments"
    __table_args__ = (
        UniqueConstraint(
            "id",
            "article_id",
            "project_id",
            "tenant_id",
            name="uq_seo_id_article_project_tenant",
        ),
        UniqueConstraint("article_id", "version", name="uq_seo_article_version"),
        ForeignKeyConstraint(
            ["article_id", "project_id", "tenant_id"],
            ["articles.id", "articles.project_id", "articles.tenant_id"],
            name="fk_seo_article_project_tenant",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["project_id", "tenant_id", "site_id"],
            ["content_projects.id", "content_projects.tenant_id", "content_projects.site_id"],
            name="fk_seo_project_tenant_site",
            ondelete="CASCADE",
        ),
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_seo_site_tenant",
            ondelete="CASCADE",
        ),
        Index("ix_seo_tenant_article", "tenant_id", "article_id"),
        Index(
            "uq_seo_one_ready_per_article",
            "article_id",
            unique=True,
            postgresql_where=text("ready_for_handoff IS TRUE"),
        ),
        CheckConstraint(
            "NOT ready_for_handoff OR (status = 'approved' AND validation_passed IS TRUE)",
            name="ck_seo_ready_requires_approved_and_validated",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("seo"))
    project_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("content_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    site_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False, index=True
    )
    article_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("articles.id", ondelete="CASCADE"), nullable=False, index=True
    )
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="draft", nullable=False)
    ready_for_handoff: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    seo_title: Mapped[str] = mapped_column(String(400), nullable=False)
    meta_description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    slug: Mapped[str] = mapped_column(String(255), nullable=False)
    canonical_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    robots_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    focus_keyword: Mapped[str] = mapped_column(String(300), default="", nullable=False)
    secondary_keywords_json: Mapped[list[Any]] = mapped_column(
        JSONVariant, default=list, nullable=False
    )

    internal_links_json: Mapped[list[Any]] = mapped_column(
        JSONVariant, default=list, nullable=False
    )
    external_links_json: Mapped[list[Any]] = mapped_column(
        JSONVariant, default=list, nullable=False
    )
    schema_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    rank_math_payload_json: Mapped[dict[str, Any]] = mapped_column(
        JSONVariant, default=dict, nullable=False
    )

    seo_score: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    validation_results_json: Mapped[list[Any]] = mapped_column(
        JSONVariant, default=list, nullable=False
    )
    validation_passed: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)

    ai_provider_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    ai_model_key: Mapped[str | None] = mapped_column(String(160), nullable=True)
    ai_correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    measured_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    estimated_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    cost_basis: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)

    submitted_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reviewed_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_note: Mapped[str | None] = mapped_column(Text, nullable=True)

    article: Mapped[Article] = relationship(
        back_populates="seo_enrichments", foreign_keys=[article_id]
    )


import icpe.db.auth_models  # noqa: E402, F401
import icpe.db.wp_models  # noqa: E402, F401

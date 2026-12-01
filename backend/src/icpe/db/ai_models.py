"""Normalized PostgreSQL ORM models for Multi-Provider AI & Decision Intelligence."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from icpe.db.base import Base, JSONVariant, TenantScopedMixin, TimestampMixin, utcnow
from icpe.db.models import new_id


class AICapability(Base):
    __tablename__ = "ai_capabilities"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str] = mapped_column(Text, default="", nullable=False)
    input_formats_json: Mapped[list[Any]] = mapped_column(JSONVariant, default=list, nullable=False)
    output_formats_json: Mapped[list[Any]] = mapped_column(
        JSONVariant, default=list, nullable=False
    )


class AIProvider(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "ai_providers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_ai_providers_tenant_name"),
        Index("ix_ai_providers_tenant_enabled", "tenant_id", "is_enabled"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("aip"))
    vendor: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(150), nullable=False)
    adapter_type: Mapped[str] = mapped_column(String(64), nullable=False)
    base_url: Mapped[str] = mapped_column(String(500), default="", nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    health_status: Mapped[str] = mapped_column(String(32), default="unknown", nullable=False)
    failure_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    circuit_open_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(Text, nullable=True)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    encrypted_credentials: Mapped[str] = mapped_column(Text, default="", nullable=False)

    models: Mapped[list[AIModel]] = relationship(
        back_populates="provider", cascade="all, delete-orphan"
    )
    capabilities: Mapped[list[ProviderCapability]] = relationship(
        back_populates="provider", cascade="all, delete-orphan"
    )


class ProviderCapability(Base, TenantScopedMixin):
    __tablename__ = "provider_capabilities"
    __table_args__ = (
        UniqueConstraint("provider_id", "capability_id", name="uq_provider_capability"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("pcap"))
    provider_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("ai_providers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    capability_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("ai_capabilities.id", ondelete="CASCADE"), nullable=False, index=True
    )
    supported_inputs_json: Mapped[list[Any]] = mapped_column(
        JSONVariant, default=list, nullable=False
    )
    supported_outputs_json: Mapped[list[Any]] = mapped_column(
        JSONVariant, default=list, nullable=False
    )

    provider: Mapped[AIProvider] = relationship(back_populates="capabilities")


class AIModel(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "ai_models"
    __table_args__ = (
        UniqueConstraint("provider_id", "model_key", name="uq_ai_models_provider_key"),
        Index("ix_ai_models_tenant_enabled", "tenant_id", "is_enabled"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("aim"))
    provider_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("ai_providers.id", ondelete="CASCADE"), nullable=False, index=True
    )
    model_key: Mapped[str] = mapped_column(String(150), nullable=False)
    display_name: Mapped[str] = mapped_column(String(200), nullable=False)
    capabilities_json: Mapped[list[Any]] = mapped_column(JSONVariant, default=list, nullable=False)
    input_formats_json: Mapped[list[Any]] = mapped_column(JSONVariant, default=list, nullable=False)
    output_formats_json: Mapped[list[Any]] = mapped_column(
        JSONVariant, default=list, nullable=False
    )
    context_window: Mapped[int | None] = mapped_column(Integer, nullable=True)
    input_cost_per_1m: Mapped[float | None] = mapped_column(Float, nullable=True)
    output_cost_per_1m: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    quality_tier: Mapped[int] = mapped_column(Integer, default=3, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    provider: Mapped[AIProvider] = relationship(back_populates="models")


class AITaskProfile(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "ai_task_profiles"
    __table_args__ = (
        UniqueConstraint("tenant_id", "task_key", name="uq_ai_task_profiles_tenant_key"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("tp"))
    task_key: Mapped[str] = mapped_column(String(100), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    required_capability: Mapped[str] = mapped_column(String(64), nullable=False)
    routing_preference: Mapped[str] = mapped_column(String(32), default="balanced", nullable=False)
    confidence_threshold: Mapped[float] = mapped_column(Float, default=0.75, nullable=False)
    max_budget_usd_daily: Mapped[float | None] = mapped_column(Float, nullable=True)
    timeout_seconds: Mapped[float] = mapped_column(Float, default=20.0, nullable=False)
    max_retries: Mapped[int] = mapped_column(Integer, default=2, nullable=False)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)

    routing_rules: Mapped[list[AIRoutingRule]] = relationship(
        back_populates="task_profile", cascade="all, delete-orphan"
    )
    fallback_rules: Mapped[list[AIFallbackRule]] = relationship(
        back_populates="task_profile", cascade="all, delete-orphan"
    )


class AIRoutingRule(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "ai_routing_rules"
    __table_args__ = (Index("ix_ai_routing_rules_profile_prio", "task_profile_id", "priority"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("rr"))
    task_profile_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("ai_task_profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("ai_providers.id", ondelete="CASCADE"), nullable=False
    )
    model_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("ai_models.id", ondelete="SET NULL"), nullable=True
    )
    priority: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    task_profile: Mapped[AITaskProfile] = relationship(back_populates="routing_rules")


class AIFallbackRule(Base, TimestampMixin, TenantScopedMixin):
    __tablename__ = "ai_fallback_rules"
    __table_args__ = (Index("ix_ai_fallback_rules_profile_prio", "task_profile_id", "priority"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("fb"))
    task_profile_id: Mapped[str] = mapped_column(
        String(64),
        ForeignKey("ai_task_profiles.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    from_provider_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("ai_providers.id", ondelete="CASCADE"), nullable=True
    )
    fallback_provider_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("ai_providers.id", ondelete="CASCADE"), nullable=False
    )
    fallback_model_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("ai_models.id", ondelete="SET NULL"), nullable=True
    )
    priority: Mapped[int] = mapped_column(Integer, default=10, nullable=False)
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)

    task_profile: Mapped[AITaskProfile] = relationship(back_populates="fallback_rules")


class AIUsageRecord(Base, TenantScopedMixin):
    __tablename__ = "ai_usage_records"
    __table_args__ = (
        Index("ix_ai_usage_tenant_task_date", "tenant_id", "task_key", "recorded_at"),
        Index("ix_ai_usage_provider_model", "tenant_id", "provider_name", "model_key"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("usg"))
    site_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("sites.id", ondelete="SET NULL"), nullable=True, index=True
    )
    task_key: Mapped[str] = mapped_column(String(100), nullable=False)
    capability: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("ai_providers.id", ondelete="SET NULL"), nullable=True
    )
    provider_name: Mapped[str] = mapped_column(String(150), nullable=False)
    model_key: Mapped[str] = mapped_column(String(150), nullable=False)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    measured_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    estimated_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    cost_basis: Mapped[str] = mapped_column(String(24), default="unknown", nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="success", nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class AIRequestLog(Base, TenantScopedMixin):
    __tablename__ = "ai_request_logs"
    __table_args__ = (
        Index("ix_ai_req_logs_tenant_corr", "tenant_id", "correlation_id"),
        Index("ix_ai_req_logs_tenant_created", "tenant_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("rlog"))
    site_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    task_key: Mapped[str] = mapped_column(String(100), nullable=False)
    capability: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_name: Mapped[str] = mapped_column(String(150), nullable=False)
    model_key: Mapped[str] = mapped_column(String(150), nullable=False)
    attempt_number: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    is_fallback: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    latency_ms: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    request_meta_json: Mapped[dict[str, Any]] = mapped_column(
        JSONVariant, default=dict, nullable=False
    )
    response_meta_json: Mapped[dict[str, Any]] = mapped_column(
        JSONVariant, default=dict, nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class AIEvaluationRecord(Base, TenantScopedMixin):
    __tablename__ = "ai_evaluation_records"
    __table_args__ = (Index("ix_ai_eval_tenant_task", "tenant_id", "task_key", "evaluated_at"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("eval"))
    task_key: Mapped[str] = mapped_column(String(100), nullable=False)
    dataset_name: Mapped[str] = mapped_column(String(150), nullable=False)
    provider_name: Mapped[str] = mapped_column(String(150), nullable=False)
    model_key: Mapped[str] = mapped_column(String(150), nullable=False)
    sample_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    accuracy_score: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    avg_latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_cost_usd: Mapped[float | None] = mapped_column(Float, nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    metrics_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    evaluated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )

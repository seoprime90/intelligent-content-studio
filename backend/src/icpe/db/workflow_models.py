"""SQLAlchemy ORM models for CP-07 Multi-Step Content Workflow Orchestration."""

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
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from icpe.db.base import Base, JSONVariant, TenantScopedMixin, TimestampMixin, utcnow
from icpe.db.models import new_id


class WorkflowDefinition(Base, TimestampMixin, TenantScopedMixin):
    """Tenant-scoped curated workflow definition."""

    __tablename__ = "workflow_definitions"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_wf_defs_id_tenant"),
        UniqueConstraint("tenant_id", "template_key", name="uq_wf_defs_tenant_key"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wfd"))
    tenant_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("tenants.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    template_key: Mapped[str] = mapped_column(String(128), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    current_version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    enabled: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )


class WorkflowDefinitionVersion(Base, TenantScopedMixin):
    """Immutable pinned version of a tenant workflow definition."""

    __tablename__ = "workflow_definition_versions"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_wf_def_versions_id_tenant"),
        UniqueConstraint(
            "tenant_id",
            "definition_id",
            "version",
            name="uq_wf_def_versions_key",
        ),
        ForeignKeyConstraint(
            ["definition_id", "tenant_id"],
            ["workflow_definitions.id", "workflow_definitions.tenant_id"],
            name="fk_wf_def_versions_def_tenant",
            ondelete="RESTRICT",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wfdv"))
    definition_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    graph_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    config_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class WorkflowRun(Base, TimestampMixin, TenantScopedMixin):
    """Canonical tenant-scoped workflow execution state."""

    __tablename__ = "workflow_runs"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", name="uq_wf_runs_id_tenant"),
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_wf_runs_idem"),
        ForeignKeyConstraint(
            ["definition_version_id", "tenant_id"],
            ["workflow_definition_versions.id", "workflow_definition_versions.tenant_id"],
            name="fk_wf_runs_def_version_tenant",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["project_id", "tenant_id"],
            ["content_projects.id", "content_projects.tenant_id"],
            name="fk_wf_runs_project_tenant",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["site_id", "tenant_id"],
            ["sites.id", "sites.tenant_id"],
            name="fk_wf_runs_site_tenant",
            ondelete="RESTRICT",
        ),
        Index("ix_wf_runs_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wfr"))
    definition_version_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    project_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    site_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    current_step_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(128), nullable=False)
    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    fencing_token: Mapped[int] = mapped_column(
        BigInteger, default=0, server_default="0", nullable=False
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    attempt_count: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0", nullable=False
    )
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkflowStepRun(Base, TimestampMixin, TenantScopedMixin):
    """Per-step execution attempt state within a workflow run."""

    __tablename__ = "workflow_step_runs"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "run_id",
            "step_key",
            "attempt",
            name="uq_wf_steps_run_key_attempt",
        ),
        ForeignKeyConstraint(
            ["run_id", "tenant_id"],
            ["workflow_runs.id", "workflow_runs.tenant_id"],
            name="fk_wf_steps_run_tenant",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wfs"))
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    step_key: Mapped[str] = mapped_column(String(64), nullable=False)
    attempt: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    input_ref_json: Mapped[dict[str, Any]] = mapped_column(
        JSONVariant, default=dict, nullable=False
    )
    output_ref_json: Mapped[dict[str, Any]] = mapped_column(
        JSONVariant, default=dict, nullable=False
    )
    domain_job_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class WorkflowApprovalRequest(Base, TenantScopedMixin):
    """Persisted human approval request synchronized with domain approval gates."""

    __tablename__ = "workflow_approval_requests"
    __table_args__ = (
        Index(
            "uq_wf_approvals_pending_step",
            "tenant_id",
            "run_id",
            "step_key",
            unique=True,
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
        Index(
            "uq_wf_approvals_pending_target",
            "tenant_id",
            "target_type",
            "target_id",
            unique=True,
            postgresql_where=text("status = 'pending'"),
            sqlite_where=text("status = 'pending'"),
        ),
        ForeignKeyConstraint(
            ["run_id", "tenant_id"],
            ["workflow_runs.id", "workflow_runs.tenant_id"],
            name="fk_wf_approvals_run_tenant",
            ondelete="CASCADE",
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wfa"))
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    step_key: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str] = mapped_column(String(32), nullable=False)
    target_id: Mapped[str] = mapped_column(String(64), nullable=False)
    required_role: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="pending", nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)
    approval_context_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    requested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    decided_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    decision_reason: Mapped[str | None] = mapped_column(Text, nullable=True)


class WorkflowEvent(Base, TenantScopedMixin):
    """Append-only redacted audit log for workflow lifecycle transitions."""

    __tablename__ = "workflow_events"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "tenant_id"],
            ["workflow_runs.id", "workflow_runs.tenant_id"],
            name="fk_wf_events_run_tenant",
            ondelete="CASCADE",
        ),
        Index("ix_wf_events_tenant_run_created", "tenant_id", "run_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("wfe"))
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    step_key: Mapped[str | None] = mapped_column(String(64), nullable=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_type: Mapped[str] = mapped_column(String(32), nullable=False)
    actor_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    details_json: Mapped[dict[str, Any]] = mapped_column(JSONVariant, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class WorkflowDispatch(Base):
    """Global non-sensitive control-plane outbox index for `workflow_runs` (ADR-008)."""

    __tablename__ = "workflow_dispatch"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "tenant_id"],
            ["workflow_runs.id", "workflow_runs.tenant_id"],
            name="fk_wf_dispatch_run_tenant",
            ondelete="CASCADE",
        ),
        Index("ix_wf_dispatch_due", "status", "available_at", "lease_expires_at"),
    )

    run_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    available_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )


class WorkflowCheckpoint(Base):
    """Tenant-isolated LangGraph checkpoint storage (Alembic-owned, FORCE RLS)."""

    __tablename__ = "workflow_checkpoints"
    __table_args__ = (
        CheckConstraint(
            "thread_id = tenant_id || ':' || run_id",
            name="ck_wf_checkpoints_thread_run",
        ),
        ForeignKeyConstraint(
            ["run_id", "tenant_id"],
            ["workflow_runs.id", "workflow_runs.tenant_id"],
            name="fk_wf_checkpoints_run_tenant",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    thread_id: Mapped[str] = mapped_column(String(140), primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(
        String(128), primary_key=True, default="", server_default=""
    )
    checkpoint_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    parent_checkpoint_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    checkpoint_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    metadata_type: Mapped[str] = mapped_column(String(64), nullable=False)
    metadata_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utcnow, nullable=False
    )


class WorkflowCheckpointWrite(Base):
    """Tenant-isolated LangGraph pending-writes storage (Alembic-owned, FORCE RLS)."""

    __tablename__ = "workflow_checkpoint_writes"
    __table_args__ = (
        CheckConstraint(
            "thread_id = tenant_id || ':' || run_id",
            name="ck_wf_checkpoint_writes_thread_run",
        ),
        ForeignKeyConstraint(
            ["run_id", "tenant_id"],
            ["workflow_runs.id", "workflow_runs.tenant_id"],
            name="fk_wf_checkpoint_writes_run_tenant",
            ondelete="CASCADE",
        ),
    )

    tenant_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    thread_id: Mapped[str] = mapped_column(String(140), primary_key=True)
    checkpoint_ns: Mapped[str] = mapped_column(
        String(128), primary_key=True, default="", server_default=""
    )
    checkpoint_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    task_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    idx: Mapped[int] = mapped_column(Integer, primary_key=True)
    channel: Mapped[str] = mapped_column(String(128), nullable=False)
    type: Mapped[str] = mapped_column(String(64), nullable=False)
    value_blob: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)

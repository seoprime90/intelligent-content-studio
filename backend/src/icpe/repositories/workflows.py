"""Repository for CP-07 workflow runs, step runs, approvals, dispatch, and append-only events."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.base import utcnow
from icpe.db.workflow_models import (
    WorkflowApprovalRequest,
    WorkflowDefinition,
    WorkflowDefinitionVersion,
    WorkflowDispatch,
    WorkflowEvent,
    WorkflowRun,
    WorkflowStepRun,
)
from icpe.repositories.base import EntityNotFoundError, ValidationConflictError

_SENSITIVE_EVENT_KEYS: frozenset[str] = frozenset(
    {
        "access_token",
        "api_key",
        "apikey",
        "app_password",
        "auth_token",
        "authorization",
        "bearer",
        "client_secret",
        "cookie",
        "credential",
        "credentials",
        "password",
        "private_key",
        "proxy-authorization",
        "raw_html",
        "refresh_token",
        "secret",
        "secret_key",
        "serialized_html",
        "set-cookie",
        "token",
        "x-wp-nonce",
    }
)


def _redact_value(value: Any) -> Any:
    if isinstance(value, Mapping):
        return _redact_event_details(value)
    if isinstance(value, (list, tuple)):
        return [_redact_value(item) for item in value]
    return value


def _redact_event_details(details: Mapping[str, Any] | None) -> dict[str, Any]:
    if not details:
        return {}
    redacted: dict[str, Any] = {}
    for key, value in details.items():
        if str(key).lower() in _SENSITIVE_EVENT_KEYS:
            redacted[key] = "[REDACTED]"
        else:
            redacted[key] = _redact_value(value)
    return redacted


class WorkflowRepository:
    """Tenant-scoped repository for CP-07 workflow state.

    `workflow_events` is strictly append-only at the repository/service layer:
    only `append_event` and `list_events` are provided.
    """

    async def set_lock_timeout(self, session: AsyncSession, *, timeout_ms: int = 5000) -> None:
        """Bound PostgreSQL lock wait time for the current transaction."""
        bind = session.get_bind()
        if bind is not None and bind.dialect.name == "postgresql":
            bounded_ms = max(100, int(timeout_ms))
            await session.execute(text(f"SET LOCAL lock_timeout = '{bounded_ms}ms'"))

    async def get_definition_version(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        definition_id: str,
        version: int,
    ) -> tuple[WorkflowDefinition, WorkflowDefinitionVersion]:
        res = await session.execute(
            select(WorkflowDefinition, WorkflowDefinitionVersion)
            .join(
                WorkflowDefinitionVersion,
                (WorkflowDefinitionVersion.definition_id == WorkflowDefinition.id)
                & (WorkflowDefinitionVersion.tenant_id == WorkflowDefinition.tenant_id),
            )
            .where(
                WorkflowDefinition.id == definition_id,
                WorkflowDefinition.tenant_id == tenant_id,
                WorkflowDefinitionVersion.version == version,
            )
        )
        row = res.first()
        if row is None:
            raise EntityNotFoundError(
                f"WorkflowDefinition '{definition_id}' version {version} not found in tenant scope"
            )
        return row[0], row[1]

    async def get_run(self, session: AsyncSession, *, tenant_id: str, run_id: str) -> WorkflowRun:
        res = await session.execute(
            select(WorkflowRun).where(
                WorkflowRun.id == run_id,
                WorkflowRun.tenant_id == tenant_id,
            )
        )
        run = res.scalar_one_or_none()
        if run is None:
            raise EntityNotFoundError(f"WorkflowRun '{run_id}' not found in tenant scope")
        return run

    async def get_run_for_update(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        skip_locked: bool = False,
    ) -> WorkflowRun | None:
        stmt = (
            select(WorkflowRun)
            .where(
                WorkflowRun.id == run_id,
                WorkflowRun.tenant_id == tenant_id,
            )
            .with_for_update(skip_locked=skip_locked)
            .execution_options(populate_existing=True)
        )
        res = await session.execute(stmt)
        run = res.scalar_one_or_none()
        if run is None and not skip_locked:
            raise EntityNotFoundError(f"WorkflowRun '{run_id}' not found in tenant scope")
        return run

    async def get_run_by_idempotency_key(
        self, session: AsyncSession, *, tenant_id: str, idempotency_key: str
    ) -> WorkflowRun | None:
        res = await session.execute(
            select(WorkflowRun).where(
                WorkflowRun.tenant_id == tenant_id,
                WorkflowRun.idempotency_key == idempotency_key,
            )
        )
        return res.scalar_one_or_none()

    async def create_run(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        definition_version_id: str,
        project_id: str,
        site_id: str,
        idempotency_key: str,
        current_step_key: str | None = None,
        status: str = "queued",
    ) -> WorkflowRun:
        run = WorkflowRun(
            tenant_id=tenant_id,
            definition_version_id=definition_version_id,
            project_id=project_id,
            site_id=site_id,
            status=status,
            current_step_key=current_step_key,
            version=1,
            idempotency_key=idempotency_key,
        )
        session.add(run)
        try:
            await session.flush()
        except IntegrityError as exc:
            raise ValidationConflictError(
                f"WorkflowRun idempotency or foreign-key conflict for key '{idempotency_key}'"
            ) from exc
        return run

    async def get_approval_nonlocking(
        self, session: AsyncSession, *, tenant_id: str, approval_id: str
    ) -> WorkflowApprovalRequest:
        res = await session.execute(
            select(WorkflowApprovalRequest).where(
                WorkflowApprovalRequest.id == approval_id,
                WorkflowApprovalRequest.tenant_id == tenant_id,
            )
        )
        approval = res.scalar_one_or_none()
        if approval is None:
            raise EntityNotFoundError(
                f"WorkflowApprovalRequest '{approval_id}' not found in tenant scope"
            )
        return approval

    async def get_approval_for_update(
        self, session: AsyncSession, *, tenant_id: str, approval_id: str
    ) -> WorkflowApprovalRequest:
        res = await session.execute(
            select(WorkflowApprovalRequest)
            .where(
                WorkflowApprovalRequest.id == approval_id,
                WorkflowApprovalRequest.tenant_id == tenant_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        approval = res.scalar_one_or_none()
        if approval is None:
            raise EntityNotFoundError(
                f"WorkflowApprovalRequest '{approval_id}' not found in tenant scope"
            )
        return approval

    async def list_pending_approvals_for_target(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        target_type: str,
        target_id: str,
    ) -> list[WorkflowApprovalRequest]:
        """Non-locking lookup of pending approvals for a domain target."""
        res = await session.execute(
            select(WorkflowApprovalRequest)
            .where(
                WorkflowApprovalRequest.tenant_id == tenant_id,
                WorkflowApprovalRequest.target_type == target_type,
                WorkflowApprovalRequest.target_id == target_id,
                WorkflowApprovalRequest.status == "pending",
            )
            .order_by(WorkflowApprovalRequest.id.asc())
        )
        return list(res.scalars().all())

    async def get_latest_approval_for_target(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        target_type: str,
        target_id: str,
    ) -> WorkflowApprovalRequest | None:
        """Non-locking lookup of the most recent approval row for a domain target."""
        res = await session.execute(
            select(WorkflowApprovalRequest)
            .where(
                WorkflowApprovalRequest.tenant_id == tenant_id,
                WorkflowApprovalRequest.target_type == target_type,
                WorkflowApprovalRequest.target_id == target_id,
            )
            .order_by(
                WorkflowApprovalRequest.requested_at.desc(),
                WorkflowApprovalRequest.id.desc(),
            )
            .limit(1)
        )
        return res.scalar_one_or_none()

    async def list_pending_approvals_for_run_for_update(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
    ) -> list[WorkflowApprovalRequest]:
        """Lock all pending approvals for a run in deterministic id ASC order."""
        res = await session.execute(
            select(WorkflowApprovalRequest)
            .where(
                WorkflowApprovalRequest.tenant_id == tenant_id,
                WorkflowApprovalRequest.run_id == run_id,
                WorkflowApprovalRequest.status == "pending",
            )
            .order_by(WorkflowApprovalRequest.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return list(res.scalars().all())

    async def list_due_pending_approvals_nonlocking(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        now: datetime,
        limit: int = 100,
    ) -> list[WorkflowApprovalRequest]:
        res = await session.execute(
            select(WorkflowApprovalRequest)
            .where(
                WorkflowApprovalRequest.tenant_id == tenant_id,
                WorkflowApprovalRequest.status == "pending",
                WorkflowApprovalRequest.expires_at <= now,
            )
            .order_by(WorkflowApprovalRequest.expires_at.asc(), WorkflowApprovalRequest.id.asc())
            .limit(limit)
        )
        return list(res.scalars().all())

    async def create_approval_request(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        step_key: str,
        target_type: str,
        target_id: str,
        required_role: str,
        approval_context_hash: str,
        requested_at: datetime,
        expires_at: datetime,
    ) -> WorkflowApprovalRequest:
        approval = WorkflowApprovalRequest(
            tenant_id=tenant_id,
            run_id=run_id,
            step_key=step_key,
            target_type=target_type,
            target_id=target_id,
            required_role=required_role,
            status="pending",
            version=1,
            approval_context_hash=approval_context_hash,
            requested_at=requested_at,
            expires_at=expires_at,
        )
        session.add(approval)
        try:
            await session.flush()
        except IntegrityError as exc:
            raise ValidationConflictError(
                f"Pending approval already exists for target ({target_type}, {target_id}) "
                f"or step '{step_key}'"
            ) from exc
        return approval

    async def list_step_runs_for_update(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        statuses: tuple[str, ...] | None = None,
    ) -> list[WorkflowStepRun]:
        """Lock step runs for a run in deterministic id ASC order."""
        stmt = select(WorkflowStepRun).where(
            WorkflowStepRun.tenant_id == tenant_id,
            WorkflowStepRun.run_id == run_id,
        )
        if statuses is not None:
            stmt = stmt.where(WorkflowStepRun.status.in_(statuses))
        stmt = (
            stmt.order_by(WorkflowStepRun.id.asc())
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        res = await session.execute(stmt)
        return list(res.scalars().all())

    async def create_step_run(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        step_key: str,
        attempt: int = 1,
        status: str = "pending",
        input_ref_json: dict[str, Any] | None = None,
    ) -> WorkflowStepRun:
        step = WorkflowStepRun(
            tenant_id=tenant_id,
            run_id=run_id,
            step_key=step_key,
            attempt=attempt,
            status=status,
            input_ref_json=input_ref_json or {},
            output_ref_json={},
        )
        session.add(step)
        await session.flush()
        return step

    async def get_dispatch_for_update(
        self, session: AsyncSession, *, tenant_id: str, run_id: str
    ) -> WorkflowDispatch | None:
        res = await session.execute(
            select(WorkflowDispatch)
            .where(
                WorkflowDispatch.run_id == run_id,
                WorkflowDispatch.tenant_id == tenant_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return res.scalar_one_or_none()

    async def upsert_dispatch_queued(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        available_at: datetime | None = None,
    ) -> WorkflowDispatch:
        now = available_at or utcnow()
        existing = await self.get_dispatch_for_update(session, tenant_id=tenant_id, run_id=run_id)
        if existing is not None:
            existing.status = "queued"
            existing.available_at = now
            existing.lease_expires_at = None
            await session.flush()
            return existing
        dispatch = WorkflowDispatch(
            run_id=run_id,
            tenant_id=tenant_id,
            status="queued",
            available_at=now,
            lease_expires_at=None,
        )
        session.add(dispatch)
        await session.flush()
        return dispatch

    async def append_event(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        step_key: str | None,
        event_type: str,
        actor_type: str,
        actor_id: str | None,
        details_json: dict[str, Any] | None = None,
    ) -> WorkflowEvent:
        """Append-only insert into workflow_events with sensitive-key redaction."""
        evt = WorkflowEvent(
            tenant_id=tenant_id,
            run_id=run_id,
            step_key=step_key,
            event_type=event_type,
            actor_type=actor_type,
            actor_id=actor_id,
            details_json=_redact_event_details(details_json),
        )
        session.add(evt)
        await session.flush()
        return evt

    async def list_events(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        run_id: str,
        limit: int = 100,
        offset: int = 0,
    ) -> list[WorkflowEvent]:
        res = await session.execute(
            select(WorkflowEvent)
            .where(
                WorkflowEvent.tenant_id == tenant_id,
                WorkflowEvent.run_id == run_id,
            )
            .order_by(WorkflowEvent.created_at.asc(), WorkflowEvent.id.asc())
            .limit(limit)
            .offset(offset)
        )
        return list(res.scalars().all())

    async def list_definitions(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        enabled_only: bool = True,
    ) -> list[WorkflowDefinition]:
        stmt = select(WorkflowDefinition).where(WorkflowDefinition.tenant_id == tenant_id)
        if enabled_only:
            stmt = stmt.where(WorkflowDefinition.enabled.is_(True))
        stmt = stmt.order_by(WorkflowDefinition.name.asc(), WorkflowDefinition.id.asc())
        res = await session.execute(stmt)
        return list(res.scalars().all())

    async def get_definition(
        self, session: AsyncSession, *, tenant_id: str, definition_id: str
    ) -> WorkflowDefinition:
        res = await session.execute(
            select(WorkflowDefinition).where(
                WorkflowDefinition.id == definition_id,
                WorkflowDefinition.tenant_id == tenant_id,
            )
        )
        definition = res.scalar_one_or_none()
        if definition is None:
            raise EntityNotFoundError(
                f"WorkflowDefinition '{definition_id}' not found in tenant scope"
            )
        return definition

    async def list_runs(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        status: str | None = None,
        project_id: str | None = None,
        site_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[WorkflowRun]:
        stmt = select(WorkflowRun).where(WorkflowRun.tenant_id == tenant_id)
        if status is not None:
            stmt = stmt.where(WorkflowRun.status == status)
        if project_id is not None:
            stmt = stmt.where(WorkflowRun.project_id == project_id)
        if site_id is not None:
            stmt = stmt.where(WorkflowRun.site_id == site_id)
        stmt = (
            stmt.order_by(WorkflowRun.created_at.desc(), WorkflowRun.id.desc())
            .limit(limit)
            .offset(offset)
        )
        res = await session.execute(stmt)
        return list(res.scalars().all())

    async def list_step_runs_for_run(
        self, session: AsyncSession, *, tenant_id: str, run_id: str
    ) -> list[WorkflowStepRun]:
        res = await session.execute(
            select(WorkflowStepRun)
            .where(
                WorkflowStepRun.tenant_id == tenant_id,
                WorkflowStepRun.run_id == run_id,
            )
            .order_by(WorkflowStepRun.created_at.asc(), WorkflowStepRun.id.asc())
        )
        return list(res.scalars().all())

    async def list_approvals_for_run(
        self, session: AsyncSession, *, tenant_id: str, run_id: str
    ) -> list[WorkflowApprovalRequest]:
        res = await session.execute(
            select(WorkflowApprovalRequest)
            .where(
                WorkflowApprovalRequest.tenant_id == tenant_id,
                WorkflowApprovalRequest.run_id == run_id,
            )
            .order_by(WorkflowApprovalRequest.requested_at.asc(), WorkflowApprovalRequest.id.asc())
        )
        return list(res.scalars().all())

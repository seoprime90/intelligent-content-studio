"""Domain event persistence and in-process async handler bus."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from icpe.db.models import DomainEvent

EventHandler = Callable[[DomainEvent], Awaitable[None]]


@dataclass
class EventBus:
    """Stores domain events in PostgreSQL and notifies subscribed async handlers."""

    def __post_init__(self) -> None:
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)

    def subscribe(self, event_type: str, handler: EventHandler) -> None:
        self._handlers[event_type].append(handler)

    async def publish(
        self,
        session: AsyncSession,
        *,
        tenant_id: str,
        site_id: str | None,
        event_type: str,
        aggregate_type: str,
        aggregate_id: str,
        payload: dict[str, Any] | None = None,
        actor: str = "system",
    ) -> DomainEvent:
        evt = DomainEvent(
            tenant_id=tenant_id,
            site_id=site_id,
            event_type=str(event_type),
            aggregate_type=aggregate_type,
            aggregate_id=aggregate_id,
            payload_json=payload or {},
            actor=actor,
        )
        session.add(evt)
        await session.flush()
        for handler in self._handlers.get(str(event_type), []):
            await handler(evt)
        return evt


event_bus = EventBus()

"""Tenant-isolated LangGraph checkpointer backed by Alembic-owned PG17 FORCE RLS tables."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
)
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from icpe.db.session import open_tenant_session

MAX_CHECKPOINT_BYTES = 65_536


class CheckpointCorruptionError(RuntimeError):
    """Raised when checkpoint, metadata, or pending-write deserialization fails."""


_FORBIDDEN_CHECKPOINT_KEYS: frozenset[str] = frozenset(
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


def assert_safe_checkpoint_payload(obj: Any, *, depth: int = 0) -> None:
    """Reject sensitive keys or excessive nesting before persisting checkpoint state."""
    if depth > 20:
        raise ValueError("Checkpoint payload nesting exceeds limit.")
    if isinstance(obj, Mapping):
        for key, value in obj.items():
            if str(key).lower() in _FORBIDDEN_CHECKPOINT_KEYS:
                raise ValueError(f"Forbidden sensitive key '{key}' in checkpoint state.")
            assert_safe_checkpoint_payload(value, depth=depth + 1)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            assert_safe_checkpoint_payload(item, depth=depth + 1)


class TenantPostgresCheckpointSaver(BaseCheckpointSaver[str]):
    """Alembic-owned, FORCE-RLS-enforced `BaseCheckpointSaver` bound to `(tenant_id, run_id)`."""

    def __init__(
        self,
        *,
        session_factory: async_sessionmaker[AsyncSession],
        tenant_id: str,
        run_id: str,
    ) -> None:
        super().__init__()
        self._session_factory = session_factory
        self._tenant_id = tenant_id
        self._run_id = run_id

    def _validate_thread(self, config: RunnableConfig) -> tuple[str, str]:
        configurable = config.get("configurable") or {}
        thread_id = str(configurable.get("thread_id", ""))
        expected_thread_id = f"{self._tenant_id}:{self._run_id}"
        if thread_id != expected_thread_id:
            raise PermissionError(
                "Cross-tenant or cross-run thread_id rejected before database access."
            )
        return thread_id, self._run_id

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        thread_id, _ = self._validate_thread(config)
        configurable = config.get("configurable") or {}
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        checkpoint_id = get_checkpoint_id(config)

        async with open_tenant_session(
            self._tenant_id, session_factory=self._session_factory
        ) as db:
            if checkpoint_id:
                row = (
                    await db.execute(
                        text(
                            """
                            SELECT checkpoint_id, parent_checkpoint_id, type,
                                   checkpoint_blob, metadata_type, metadata_blob
                            FROM workflow_checkpoints
                            WHERE tenant_id = :tid AND thread_id = :th AND checkpoint_ns = :ns
                              AND checkpoint_id = :cid
                            """
                        ),
                        {
                            "tid": self._tenant_id,
                            "th": thread_id,
                            "ns": checkpoint_ns,
                            "cid": checkpoint_id,
                        },
                    )
                ).first()
            else:
                row = (
                    await db.execute(
                        text(
                            """
                            SELECT checkpoint_id, parent_checkpoint_id, type,
                                   checkpoint_blob, metadata_type, metadata_blob
                            FROM workflow_checkpoints
                            WHERE tenant_id = :tid AND thread_id = :th AND checkpoint_ns = :ns
                            ORDER BY checkpoint_id DESC
                            LIMIT 1
                            """
                        ),
                        {"tid": self._tenant_id, "th": thread_id, "ns": checkpoint_ns},
                    )
                ).first()

            if row is None:
                return None

            cid, parent_cid, ck_type, ck_blob, meta_type, meta_blob = row
            writes_rows = (
                await db.execute(
                    text(
                        """
                        SELECT task_id, channel, type, value_blob
                        FROM workflow_checkpoint_writes
                        WHERE tenant_id = :tid AND thread_id = :th AND checkpoint_ns = :ns
                          AND checkpoint_id = :cid
                        ORDER BY task_id ASC, idx ASC
                        """
                    ),
                    {"tid": self._tenant_id, "th": thread_id, "ns": checkpoint_ns, "cid": cid},
                )
            ).all()

        try:
            checkpoint: Checkpoint = self.serde.loads_typed((ck_type, bytes(ck_blob)))
        except Exception as exc:
            raise CheckpointCorruptionError(
                f"Corrupted checkpoint payload for thread='{thread_id}' checkpoint='{cid}'."
            ) from exc

        try:
            metadata: CheckpointMetadata = self.serde.loads_typed((meta_type, bytes(meta_blob)))
        except Exception as exc:
            raise CheckpointCorruptionError(
                f"Corrupted checkpoint metadata for thread='{thread_id}' checkpoint='{cid}'."
            ) from exc

        pending_writes: list[tuple[str, str, Any]] = []
        for task_id, channel, w_type, w_blob in writes_rows:
            try:
                decoded_write = self.serde.loads_typed((w_type, bytes(w_blob)))
            except Exception as exc:
                raise CheckpointCorruptionError(
                    f"Corrupted pending write for thread='{thread_id}' "
                    f"checkpoint='{cid}' task='{task_id}'."
                ) from exc
            pending_writes.append((str(task_id), str(channel), decoded_write))
        parent_cfg: RunnableConfig | None = (
            {
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": str(parent_cid),
                }
            }
            if parent_cid
            else None
        )
        return CheckpointTuple(
            config={
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": str(cid),
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=parent_cfg,
            pending_writes=pending_writes,
        )

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        if config is None:
            return
        thread_id, _ = self._validate_thread(config)
        configurable = config.get("configurable") or {}
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        before_cid = get_checkpoint_id(before) if before else None
        lim = limit or 50

        async with open_tenant_session(
            self._tenant_id, session_factory=self._session_factory
        ) as db:
            rows = (
                await db.execute(
                    text(
                        """
                        SELECT checkpoint_id
                        FROM workflow_checkpoints
                        WHERE tenant_id = :tid AND thread_id = :th AND checkpoint_ns = :ns
                          AND (CAST(:before_cid AS TEXT) IS NULL
                               OR checkpoint_id < CAST(:before_cid AS TEXT))
                        ORDER BY checkpoint_id DESC
                        LIMIT :lim
                        """
                    ),
                    {
                        "tid": self._tenant_id,
                        "th": thread_id,
                        "ns": checkpoint_ns,
                        "before_cid": before_cid,
                        "lim": lim,
                    },
                )
            ).all()

        for (cid,) in rows:
            tup = await self.aget_tuple(
                {
                    "configurable": {
                        "thread_id": thread_id,
                        "checkpoint_ns": checkpoint_ns,
                        "checkpoint_id": str(cid),
                    }
                }
            )
            if tup is not None:
                if filter and not all(tup.metadata.get(k) == v for k, v in filter.items()):
                    continue
                yield tup

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        del new_versions
        thread_id, run_id = self._validate_thread(config)
        configurable = config.get("configurable") or {}
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        parent_cid = get_checkpoint_id(config)
        cid = checkpoint["id"]

        assert_safe_checkpoint_payload(checkpoint.get("channel_values", {}))
        assert_safe_checkpoint_payload(metadata)
        ck_type, ck_blob = self.serde.dumps_typed(checkpoint)
        meta_type, meta_blob = self.serde.dumps_typed(metadata)
        total_bytes = len(ck_blob) + len(meta_blob)
        if total_bytes > MAX_CHECKPOINT_BYTES:
            raise ValueError(
                f"Checkpoint+metadata payload {total_bytes} bytes exceeds "
                f"{MAX_CHECKPOINT_BYTES} limit."
            )

        async with open_tenant_session(
            self._tenant_id, session_factory=self._session_factory
        ) as db:
            await db.execute(
                text(
                    """
                    INSERT INTO workflow_checkpoints (
                        tenant_id, run_id, thread_id, checkpoint_ns, checkpoint_id,
                        parent_checkpoint_id, type, checkpoint_blob,
                        metadata_type, metadata_blob, created_at
                    ) VALUES (
                        :tid, :rid, :th, :ns, :cid, :pcid, :ctype, :cblob,
                        :mtype, :mblob, :now
                    )
                    ON CONFLICT (tenant_id, thread_id, checkpoint_ns, checkpoint_id)
                    DO UPDATE SET type = EXCLUDED.type,
                                  checkpoint_blob = EXCLUDED.checkpoint_blob,
                                  metadata_type = EXCLUDED.metadata_type,
                                  metadata_blob = EXCLUDED.metadata_blob
                    """
                ),
                {
                    "tid": self._tenant_id,
                    "rid": run_id,
                    "th": thread_id,
                    "ns": checkpoint_ns,
                    "cid": cid,
                    "pcid": parent_cid,
                    "ctype": ck_type,
                    "cblob": ck_blob,
                    "mtype": meta_type,
                    "mblob": meta_blob,
                    "now": datetime.now(UTC),
                },
            )
            await db.commit()

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": cid,
            }
        }

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        del task_path
        thread_id, run_id = self._validate_thread(config)
        configurable = config.get("configurable") or {}
        checkpoint_ns = str(configurable.get("checkpoint_ns", ""))
        cid = get_checkpoint_id(config)
        if cid is None:
            raise ValueError("checkpoint_id required for aput_writes")

        async with open_tenant_session(
            self._tenant_id, session_factory=self._session_factory
        ) as db:
            for idx, (channel, value) in enumerate(writes):
                if str(channel).lower() in _FORBIDDEN_CHECKPOINT_KEYS:
                    raise ValueError(
                        f"Forbidden sensitive key '{channel}' in pending write channel."
                    )
                assert_safe_checkpoint_payload(value)
                w_type, w_blob = self.serde.dumps_typed(value)
                if len(w_blob) > MAX_CHECKPOINT_BYTES:
                    raise ValueError("Pending write payload exceeds limit.")
                await db.execute(
                    text(
                        """
                        INSERT INTO workflow_checkpoint_writes (
                            tenant_id, run_id, thread_id, checkpoint_ns, checkpoint_id,
                            task_id, idx, channel, type, value_blob
                        ) VALUES (
                            :tid, :rid, :th, :ns, :cid, :task_id, :idx, :ch, :wtype, :wblob
                        )
                        ON CONFLICT (
                            tenant_id, thread_id, checkpoint_ns, checkpoint_id, task_id, idx
                        )
                        DO NOTHING
                        """
                    ),
                    {
                        "tid": self._tenant_id,
                        "rid": run_id,
                        "th": thread_id,
                        "ns": checkpoint_ns,
                        "cid": cid,
                        "task_id": task_id,
                        "idx": idx,
                        "ch": channel,
                        "wtype": w_type,
                        "wblob": w_blob,
                    },
                )
            await db.commit()

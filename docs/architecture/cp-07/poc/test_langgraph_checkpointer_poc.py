"""Standalone PoC proving TenantPostgresCheckpointSaver on langgraph==1.0.5 + PG17 FORCE RLS."""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, TypedDict

import pytest
import pytest_asyncio
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_id,
)
from langgraph.checkpoint.serde.jsonplus import JsonPlusSerializer
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine

PG_ADMIN_URL = "postgresql+asyncpg://icpe:icpe_dev_password@localhost:5433/icpe_test"
PG_RUNTIME_URL = (
    "postgresql+asyncpg://icpe_poc_runtime:icpe_poc_runtime_pw@localhost:5433/icpe_test"
)
MAX_CHECKPOINT_BYTES = 65_536
# Mirrors canonical `icpe.security.network._SENSITIVE_KEYS` (kept inline so the isolated PoC has zero `icpe` imports).
_SENSITIVE_KEYS = frozenset(
    {
        "authorization",
        "proxy-authorization",
        "cookie",
        "set-cookie",
        "app_password",
        "password",
        "secret",
        "token",
        "api_key",
        "x-wp-nonce",
    }
)


def _assert_safe_payload(obj: Any, *, depth: int = 0) -> None:
    if depth > 20:
        raise ValueError("Checkpoint payload nesting exceeds limit.")
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in _SENSITIVE_KEYS:
                raise ValueError(f"Forbidden sensitive key '{k}' in checkpoint state.")
            _assert_safe_payload(v, depth=depth + 1)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            _assert_safe_payload(item, depth=depth + 1)


class TenantPostgresCheckpointSaver(BaseCheckpointSaver[str]):
    """Alembic-owned, FORCE-RLS-enforced BaseCheckpointSaver for ICPE."""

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

    def _validate_thread(self, config: dict[str, Any]) -> tuple[str, str]:
        thread_id = str(config["configurable"]["thread_id"])
        expected_thread_id = f"{self._tenant_id}:{self._run_id}"
        if thread_id != expected_thread_id:
            raise PermissionError(
                "Cross-tenant or cross-run thread_id rejected before database access."
            )
        return thread_id, self._run_id

    async def aget_tuple(self, config: dict[str, Any]) -> CheckpointTuple | None:
        thread_id, _ = self._validate_thread(config)
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        checkpoint_id = get_checkpoint_id(config)

        async with self._session_factory() as db:
            await db.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                {"tid": self._tenant_id},
            )
            if checkpoint_id:
                row = (
                    await db.execute(
                        text(
                            """
                            SELECT checkpoint_id, parent_checkpoint_id, type, checkpoint_blob, metadata_type, metadata_blob
                            FROM public.poc_workflow_checkpoints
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
                            SELECT checkpoint_id, parent_checkpoint_id, type, checkpoint_blob, metadata_type, metadata_blob
                            FROM public.poc_workflow_checkpoints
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
                        FROM public.poc_workflow_checkpoint_writes
                        WHERE tenant_id = :tid AND thread_id = :th AND checkpoint_ns = :ns
                          AND checkpoint_id = :cid
                        ORDER BY task_id ASC, idx ASC
                        """
                    ),
                    {"tid": self._tenant_id, "th": thread_id, "ns": checkpoint_ns, "cid": cid},
                )
            ).all()

        checkpoint: Checkpoint = self.serde.loads_typed((ck_type, bytes(ck_blob)))
        metadata: CheckpointMetadata = self.serde.loads_typed((meta_type, bytes(meta_blob)))
        pending_writes = [
            (task_id, channel, self.serde.loads_typed((w_type, bytes(w_blob))))
            for task_id, channel, w_type, w_blob in writes_rows
        ]
        parent_cfg = (
            {
                "configurable": {
                    "thread_id": thread_id,
                    "checkpoint_ns": checkpoint_ns,
                    "checkpoint_id": parent_cid,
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
                    "checkpoint_id": cid,
                }
            },
            checkpoint=checkpoint,
            metadata=metadata,
            parent_config=parent_cfg,
            pending_writes=pending_writes,
        )

    async def alist(
        self,
        config: dict[str, Any] | None,
        *,
        filter: dict[str, Any] | None = None,
        before: dict[str, Any] | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        if config is None:
            return
        thread_id, _ = self._validate_thread(config)
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        before_cid = get_checkpoint_id(before) if before else None
        lim = limit or 50

        async with self._session_factory() as db:
            await db.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                {"tid": self._tenant_id},
            )
            rows = (
                await db.execute(
                    text(
                        """
                        SELECT checkpoint_id
                        FROM public.poc_workflow_checkpoints
                        WHERE tenant_id = :tid AND thread_id = :th AND checkpoint_ns = :ns
                          AND (CAST(:before_cid AS TEXT) IS NULL OR checkpoint_id < CAST(:before_cid AS TEXT))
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
                        "checkpoint_id": cid,
                    }
                }
            )
            if tup is not None:
                if filter and not all(tup.metadata.get(k) == v for k, v in filter.items()):
                    continue
                yield tup

    async def aput(
        self,
        config: dict[str, Any],
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> dict[str, Any]:
        del new_versions
        thread_id, run_id = self._validate_thread(config)
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        parent_cid = get_checkpoint_id(config)
        cid = checkpoint["id"]

        _assert_safe_payload(checkpoint.get("channel_values", {}))
        _assert_safe_payload(metadata)
        ck_type, ck_blob = self.serde.dumps_typed(checkpoint)
        meta_type, meta_blob = self.serde.dumps_typed(metadata)
        if len(ck_blob) + len(meta_blob) > MAX_CHECKPOINT_BYTES:
            raise ValueError(
                f"Checkpoint+metadata payload {len(ck_blob) + len(meta_blob)} bytes exceeds "
                f"{MAX_CHECKPOINT_BYTES} limit."
            )

        async with self._session_factory() as db:
            await db.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                {"tid": self._tenant_id},
            )
            await db.execute(
                text(
                    """
                    INSERT INTO public.poc_workflow_checkpoints (
                        tenant_id, run_id, thread_id, checkpoint_ns, checkpoint_id,
                        parent_checkpoint_id, type, checkpoint_blob, metadata_type, metadata_blob, created_at
                    ) VALUES (
                        :tid, :rid, :th, :ns, :cid, :pcid, :ctype, :cblob, :mtype, :mblob, :now
                    )
                    ON CONFLICT (tenant_id, thread_id, checkpoint_ns, checkpoint_id)
                    DO UPDATE SET type = EXCLUDED.type, checkpoint_blob = EXCLUDED.checkpoint_blob,
                                  metadata_type = EXCLUDED.metadata_type, metadata_blob = EXCLUDED.metadata_blob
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
        config: dict[str, Any],
        writes: list[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        del task_path
        thread_id, run_id = self._validate_thread(config)
        checkpoint_ns = str(config["configurable"].get("checkpoint_ns", ""))
        cid = get_checkpoint_id(config)
        if cid is None:
            raise ValueError("checkpoint_id required for aput_writes")

        async with self._session_factory() as db:
            await db.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                {"tid": self._tenant_id},
            )
            for idx, (channel, value) in enumerate(writes):
                if str(channel).lower() in _SENSITIVE_KEYS:
                    raise ValueError(
                        f"Forbidden sensitive key '{channel}' in pending write channel."
                    )
                _assert_safe_payload(value)
                w_type, w_blob = self.serde.dumps_typed(value)
                if len(w_blob) > MAX_CHECKPOINT_BYTES:
                    raise ValueError("Pending write payload exceeds limit.")
                await db.execute(
                    text(
                        """
                        INSERT INTO public.poc_workflow_checkpoint_writes (
                            tenant_id, run_id, thread_id, checkpoint_ns, checkpoint_id,
                            task_id, idx, channel, type, value_blob
                        ) VALUES (
                            :tid, :rid, :th, :ns, :cid, :task_id, :idx, :ch, :wtype, :wblob
                        )
                        ON CONFLICT (tenant_id, thread_id, checkpoint_ns, checkpoint_id, task_id, idx)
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

    async def adelete_thread(self, thread_id: str) -> None:
        if thread_id != f"{self._tenant_id}:{self._run_id}":
            raise PermissionError("Cross-tenant or cross-run delete rejected.")
        async with self._session_factory() as db:
            await db.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                {"tid": self._tenant_id},
            )
            await db.execute(
                text(
                    "DELETE FROM public.poc_workflow_checkpoints WHERE tenant_id = :tid AND thread_id = :th"
                ),
                {"tid": self._tenant_id, "th": thread_id},
            )
            await db.commit()


@pytest_asyncio.fixture
async def pg_poc() -> AsyncIterator[tuple[AsyncEngine, async_sessionmaker[AsyncSession]]]:
    admin = create_async_engine(PG_ADMIN_URL)
    async with admin.begin() as conn:
        await conn.execute(
            text(
                """
                DO $$
                BEGIN
                    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'icpe_poc_runtime') THEN
                        CREATE ROLE icpe_poc_runtime LOGIN PASSWORD 'icpe_poc_runtime_pw' NOBYPASSRLS NOSUPERUSER NOCREATEDB NOCREATEROLE;
                    END IF;
                END $$;
                """
            )
        )
        await conn.execute(text("DROP TABLE IF EXISTS public.poc_workflow_checkpoint_writes CASCADE;"))
        await conn.execute(text("DROP TABLE IF EXISTS public.poc_workflow_checkpoints CASCADE;"))
        await conn.execute(text("DROP TABLE IF EXISTS public.poc_workflow_runs CASCADE;"))
        for stmt in [
            "CREATE TABLE public.poc_workflow_runs (id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, UNIQUE (id, tenant_id))",
            "ALTER TABLE public.poc_workflow_runs ENABLE ROW LEVEL SECURITY",
            "ALTER TABLE public.poc_workflow_runs FORCE ROW LEVEL SECURITY",
            "CREATE POLICY poc_runs_iso ON public.poc_workflow_runs USING (tenant_id = current_setting('app.current_tenant_id', true)) WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true))",
            """CREATE TABLE public.poc_workflow_checkpoints (
                tenant_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                checkpoint_ns TEXT NOT NULL DEFAULT '',
                checkpoint_id TEXT NOT NULL,
                parent_checkpoint_id TEXT,
                type TEXT NOT NULL,
                checkpoint_blob BYTEA NOT NULL,
                metadata_type TEXT NOT NULL,
                metadata_blob BYTEA NOT NULL,
                created_at TIMESTAMPTZ NOT NULL,
                PRIMARY KEY (tenant_id, thread_id, checkpoint_ns, checkpoint_id),
                CHECK (thread_id = tenant_id || ':' || run_id),
                FOREIGN KEY (run_id, tenant_id) REFERENCES public.poc_workflow_runs(id, tenant_id) ON DELETE CASCADE
            )""",
            "ALTER TABLE public.poc_workflow_checkpoints ENABLE ROW LEVEL SECURITY",
            "ALTER TABLE public.poc_workflow_checkpoints FORCE ROW LEVEL SECURITY",
            "CREATE POLICY poc_ck_iso ON public.poc_workflow_checkpoints USING (tenant_id = current_setting('app.current_tenant_id', true)) WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true))",
            """CREATE TABLE public.poc_workflow_checkpoint_writes (
                tenant_id TEXT NOT NULL,
                run_id TEXT NOT NULL,
                thread_id TEXT NOT NULL,
                checkpoint_ns TEXT NOT NULL DEFAULT '',
                checkpoint_id TEXT NOT NULL,
                task_id TEXT NOT NULL,
                idx INTEGER NOT NULL,
                channel TEXT NOT NULL,
                type TEXT NOT NULL,
                value_blob BYTEA NOT NULL,
                PRIMARY KEY (tenant_id, thread_id, checkpoint_ns, checkpoint_id, task_id, idx),
                CHECK (thread_id = tenant_id || ':' || run_id),
                FOREIGN KEY (run_id, tenant_id) REFERENCES public.poc_workflow_runs(id, tenant_id) ON DELETE CASCADE
            )""",
            "ALTER TABLE public.poc_workflow_checkpoint_writes ENABLE ROW LEVEL SECURITY",
            "ALTER TABLE public.poc_workflow_checkpoint_writes FORCE ROW LEVEL SECURITY",
            "CREATE POLICY poc_ckw_iso ON public.poc_workflow_checkpoint_writes USING (tenant_id = current_setting('app.current_tenant_id', true)) WITH CHECK (tenant_id = current_setting('app.current_tenant_id', true))",
            "GRANT USAGE ON SCHEMA public TO icpe_poc_runtime",
            "GRANT SELECT, INSERT, UPDATE, DELETE ON public.poc_workflow_runs, public.poc_workflow_checkpoints, public.poc_workflow_checkpoint_writes TO icpe_poc_runtime",
        ]:
            await conn.execute(text(stmt))

    runtime_engine = create_async_engine(PG_RUNTIME_URL)
    runtime_factory = async_sessionmaker(runtime_engine, expire_on_commit=False)
    try:
        yield admin, runtime_factory
    finally:
        await runtime_engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text("DROP TABLE IF EXISTS public.poc_workflow_checkpoint_writes CASCADE;"))
            await conn.execute(text("DROP TABLE IF EXISTS public.poc_workflow_checkpoints CASCADE;"))
            await conn.execute(text("DROP TABLE IF EXISTS public.poc_workflow_runs CASCADE;"))
        await admin.dispose()


class _State(TypedDict):
    step_log: list[str]
    approved: bool


async def _seed_run(factory: async_sessionmaker[AsyncSession], tenant_id: str, run_id: str) -> None:
    async with factory() as db:
        await db.execute(
            text("SELECT set_config('app.current_tenant_id', :tid, true)"),
            {"tid": tenant_id},
        )
        await db.execute(
            text("INSERT INTO public.poc_workflow_runs (id, tenant_id) VALUES (:rid, :tid)"),
            {"rid": run_id, "tid": tenant_id},
        )
        await db.commit()


@pytest.mark.asyncio
async def test_langgraph_checkpointer_full_poc(
    pg_poc: tuple[AsyncEngine, async_sessionmaker[AsyncSession]],
) -> None:
    _, factory = pg_poc
    t1, t2 = f"t-{uuid.uuid4().hex[:6]}", f"t-{uuid.uuid4().hex[:6]}"
    r1, r2 = f"r-{uuid.uuid4().hex[:6]}", f"r-{uuid.uuid4().hex[:6]}"
    await _seed_run(factory, t1, r1)
    await _seed_run(factory, t2, r2)

    executed_nodes: list[str] = []

    def step_one(state: _State) -> dict[str, Any]:
        executed_nodes.append("step_one")
        return {"step_log": [*state["step_log"], "one"]}

    def approval_gate(state: _State) -> dict[str, Any]:
        executed_nodes.append("approval_gate")
        decision = interrupt({"gate": "wp_draft_gate"})
        return {"approved": bool(decision), "step_log": [*state["step_log"], "gate"]}

    def step_two(state: _State) -> dict[str, Any]:
        executed_nodes.append("step_two")
        return {"step_log": [*state["step_log"], "two"]}

    builder = StateGraph(_State)
    builder.add_node("step_one", step_one)
    builder.add_node("approval_gate", approval_gate)
    builder.add_node("step_two", step_two)
    builder.add_edge(START, "step_one")
    builder.add_edge("step_one", "approval_gate")
    builder.add_edge("approval_gate", "step_two")
    builder.add_edge("step_two", END)

    # 1. Run until interrupt with saver1
    saver1 = TenantPostgresCheckpointSaver(session_factory=factory, tenant_id=t1, run_id=r1)
    graph1 = builder.compile(checkpointer=saver1)
    cfg1 = {"configurable": {"thread_id": f"{t1}:{r1}"}}
    res1 = await graph1.ainvoke({"step_log": [], "approved": False}, config=cfg1)
    assert "__interrupt__" in res1
    assert executed_nodes == ["step_one", "approval_gate"]

    # 2. Simulate crash & fresh saver2 resume via Command(resume=True)
    executed_nodes.clear()
    saver2 = TenantPostgresCheckpointSaver(session_factory=factory, tenant_id=t1, run_id=r1)
    graph2 = builder.compile(checkpointer=saver2)
    res2 = await graph2.ainvoke(Command(resume=True), config=cfg1)
    assert res2["approved"] is True
    assert res2["step_log"] == ["one", "gate", "two"]
    # step_one was NOT re-executed after crash/resume!
    assert "step_one" not in executed_nodes

    # 3. Verify alist + aget_tuple
    history = [item async for item in saver2.alist(cfg1, limit=10)]
    assert len(history) >= 3
    latest = await saver2.aget_tuple(cfg1)
    assert latest is not None and latest.checkpoint["channel_values"]["approved"] is True

    # 4. Verify tenant isolation under NOBYPASSRLS
    saver_t2 = TenantPostgresCheckpointSaver(session_factory=factory, tenant_id=t2, run_id=r2)
    with pytest.raises(PermissionError):
        await saver_t2.aget_tuple(cfg1)
    # Even direct SQL under t2 sees 0 rows of t1
    async with factory() as db:
        await db.execute(
            text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": t2}
        )
        cnt = (
            await db.execute(text("SELECT count(*) FROM public.poc_workflow_checkpoints"))
        ).scalar_one()
        assert cnt == 0

    # 4b. Negative test: same-tenant cross-run thread_id reuse rejected by saver AND DB CHECK
    r1b = f"r-{uuid.uuid4().hex[:6]}"
    await _seed_run(factory, t1, r1b)
    saver_r1b = TenantPostgresCheckpointSaver(session_factory=factory, tenant_id=t1, run_id=r1b)
    with pytest.raises(PermissionError, match="Cross-tenant or cross-run"):
        await saver_r1b.aget_tuple(cfg1)
    with pytest.raises(IntegrityError):
        async with factory() as db:
            await db.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"), {"tid": t1}
            )
            await db.execute(
                text(
                    """
                    INSERT INTO public.poc_workflow_checkpoints (
                        tenant_id, run_id, thread_id, checkpoint_ns, checkpoint_id,
                        parent_checkpoint_id, type, checkpoint_blob, metadata_type, metadata_blob, created_at
                    ) VALUES (
                        :tid, :rid, :th, '', 'ck-reuse', NULL, 'msgpack', :b, 'msgpack', :b, :now
                    )
                    """
                ),
                {"tid": t1, "rid": r1b, "th": f"{t1}:{r1}", "b": b"\x80", "now": datetime.now(UTC)},
            )
            await db.commit()

    # 5. Sensitive key & 64 KB payload rejection (channel_values, metadata, and pending writes)
    with pytest.raises(ValueError, match="Forbidden sensitive key"):
        await saver2.aput(
            cfg1,
            {
                "v": 4,
                "id": "ck-bad",
                "ts": "2026-12-08T00:00:00Z",
                "channel_values": {"app_password": "secret"},
                "channel_versions": {},
                "versions_seen": {},
            },
            {"source": "input", "step": 1, "parents": {}},
            {},
        )
    with pytest.raises(ValueError, match="Forbidden sensitive key"):
        await saver2.aput(
            cfg1,
            {
                "v": 4,
                "id": "ck-bad-meta",
                "ts": "2026-12-08T00:00:00Z",
                "channel_values": {"step_log": ["ok"]},
                "channel_versions": {},
                "versions_seen": {},
            },
            {"source": "loop", "step": 1, "parents": {}, "api_key": "leaked-key"},
            {},
        )
    with pytest.raises(ValueError, match="Forbidden sensitive key"):
        await saver2.aput_writes(
            {"configurable": {"thread_id": f"{t1}:{r1}", "checkpoint_id": "ck-1"}},
            [("ch", {"password": "leaked-password"})],
            task_id="task-bad-val",
        )
    with pytest.raises(ValueError, match="Forbidden sensitive key"):
        await saver2.aput_writes(
            {"configurable": {"thread_id": f"{t1}:{r1}", "checkpoint_id": "ck-1"}},
            [("token", "leaked-token")],
            task_id="task-bad-ch",
        )
    for missing_canon_key in ("proxy-authorization", "set-cookie", "x-wp-nonce"):
        with pytest.raises(ValueError, match="Forbidden sensitive key"):
            await saver2.aput(
                cfg1,
                {
                    "v": 4,
                    "id": f"ck-bad-{missing_canon_key}",
                    "ts": "2026-12-08T00:00:00Z",
                    "channel_values": {missing_canon_key: "leaked"},
                    "channel_versions": {},
                    "versions_seen": {},
                },
                {"source": "input", "step": 1, "parents": {}},
                {},
            )
        with pytest.raises(ValueError, match="Forbidden sensitive key"):
            await saver2.aput_writes(
                {"configurable": {"thread_id": f"{t1}:{r1}", "checkpoint_id": "ck-1"}},
                [("ch", {missing_canon_key: "leaked"})],
                task_id=f"task-bad-{missing_canon_key}",
            )
    with pytest.raises(ValueError, match="exceeds"):
        await saver2.aput(
            cfg1,
            {
                "v": 4,
                "id": "ck-big",
                "ts": "2026-12-08T00:00:00Z",
                "channel_values": {"blob": "x" * 70_000},
                "channel_versions": {},
                "versions_seen": {},
            },
            {"source": "input", "step": 1, "parents": {}},
            {},
        )
    with pytest.raises(ValueError, match="exceeds"):
        await saver2.aput(
            cfg1,
            {
                "v": 4,
                "id": "ck-big-meta",
                "ts": "2026-12-08T00:00:00Z",
                "channel_values": {"step_log": ["ok"]},
                "channel_versions": {},
                "versions_seen": {},
            },
            {"source": "input", "step": 1, "parents": {}, "note": "y" * 70_000},
            {},
        )

    # 6. Concurrent execution across runs
    saver_r1b_graph = builder.compile(checkpointer=saver_r1b)
    await asyncio.gather(
        saver_r1b_graph.ainvoke(
            {"step_log": [], "approved": False}, config={"configurable": {"thread_id": f"{t1}:{r1b}"}}
        ),
        saver_t2.aput_writes(
            {"configurable": {"thread_id": f"{t2}:{r2}", "checkpoint_id": "ck-1"}},
            [("ch", "val")],
            task_id="task-1",
        ),
    )

    # 7. Retention & Cascade Delete
    await saver_r1b.adelete_thread(f"{t1}:{r1b}")
    assert await saver_r1b.aget_tuple({"configurable": {"thread_id": f"{t1}:{r1b}"}}) is None

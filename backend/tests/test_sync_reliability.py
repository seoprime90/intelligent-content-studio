"""Regression tests for SyncService provider isolation, SAVEPOINT safety, GSC range & N+1."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from sqlalchemy.exc import IntegrityError

import icpe.services.sync_service as sync_mod
from icpe.integrations.gsc import GSC_DATA_LAG_DAYS, GscApiError
from icpe.integrations.interfaces import ConnectionCheckResult, GscPerformanceRow
from icpe.repositories.base import ValidationConflictError
from icpe.repositories.content import DiscoveredPageInput
from icpe.services.sync_service import (
    SyncService,
    _sanitize_error_message,
    resolve_gsc_date_range,
)


def _make_page_input(
    *,
    external_id: str = "1",
    url: str = "https://shop.example/post-1/",
    focus_keyword: str | None = "کفش کوهنوردی",
) -> DiscoveredPageInput:
    return DiscoveredPageInput(
        external_id=external_id,
        content_type="post",
        wp_status="publish",
        url=url,
        canonical_url=url,
        slug=f"/post-{external_id}",
        title=f"Post {external_id}",
        meta_description="Meta",
        excerpt="Excerpt",
        categories=["cat"],
        tags=[],
        published_at=datetime(2026, 11, 1, tzinfo=UTC),
        modified_at=datetime(2026, 11, 10, tzinfo=UTC),
        focus_keyword=focus_keyword,
        rank_math_meta={"rank_math_focus_keyword": focus_keyword} if focus_keyword else {},
        rankmath_source="rest_meta" if focus_keyword else "none",
    )


class _FakeSession:
    """Tracks outer ops and nested SAVEPOINT enter/rollback without a live PG server."""

    def __init__(self) -> None:
        self.added: list[Any] = []
        self.savepoints_entered = 0
        self.savepoints_rolled_back = 0

    def add(self, obj: Any) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        return None

    @asynccontextmanager
    async def begin_nested(self):
        self.savepoints_entered += 1
        try:
            yield
        except Exception:
            self.savepoints_rolled_back += 1
            raise


def _build_service_harness(
    *,
    wp_int: Any = None,
    gsc_int: Any = None,
    pages_by_path: dict[str, Any] | None = None,
    existing_links: list[Any] | None = None,
) -> tuple[SyncService, _FakeSession, MagicMock, MagicMock, MagicMock, MagicMock, Any]:
    site = SimpleNamespace(
        id="site_1",
        tenant_id="tenant_a",
        base_url="https://shop.example",
        last_sync_at=None,
    )

    site_repo = MagicMock()
    site_repo.get_site = AsyncMock(return_value=site)

    async def _get_int(session: Any, *, tenant_id: str, site_id: str, provider: str) -> Any:
        assert tenant_id == "tenant_a"
        assert site_id == "site_1"
        if provider == "wordpress":
            return wp_int
        if provider == "gsc":
            return gsc_int
        return None

    site_repo.get_integration = AsyncMock(side_effect=_get_int)
    site_repo.decrypt_credentials = MagicMock(return_value={})

    content_repo = MagicMock()

    async def _upsert_page(session: Any, *, tenant_id: str, site_id: str, item: Any) -> Any:
        assert tenant_id == "tenant_a"
        pg = SimpleNamespace(id=f"pg_{item.external_id}", url=item.url, title=item.title)
        return pg, True

    content_repo.upsert_page = AsyncMock(side_effect=_upsert_page)
    content_repo.build_path_index = AsyncMock(return_value=pages_by_path or {})

    kw_repo = MagicMock()
    kw_store: dict[str, Any] = {}

    async def _upsert_kw(
        session: Any,
        *,
        tenant_id: str,
        site_id: str,
        keyword_text: str,
        source_name: str,
        status: str,
    ) -> Any:
        assert tenant_id == "tenant_a"
        norm = keyword_text.strip().lower()
        if norm in kw_store:
            return kw_store[norm], False
        kw = SimpleNamespace(id=f"kw_{len(kw_store) + 1}", display_keyword=keyword_text)
        kw_store[norm] = kw
        return kw, True

    kw_repo.upsert_keyword = AsyncMock(side_effect=_upsert_kw)
    kw_repo.upsert_metric = AsyncMock(return_value=(SimpleNamespace(id="km_1"), True))
    kw_repo.list_page_keywords = AsyncMock(return_value=existing_links or [])
    kw_repo.upsert_page_keyword = AsyncMock(return_value=SimpleNamespace(id="pk_1"))

    intel_repo = MagicMock()
    intel_repo.add_sync_history = AsyncMock()

    svc = SyncService(
        site_repo=site_repo,
        content_repo=content_repo,
        keyword_repo=kw_repo,
        intel_repo=intel_repo,
    )
    return svc, _FakeSession(), site_repo, content_repo, kw_repo, intel_repo, site


class _FakeCms:
    def __init__(
        self, pages: list[DiscoveredPageInput] | None = None, error: Exception | None = None
    ):
        self._pages = pages or []
        self._error = error

    async def test_connection(self) -> ConnectionCheckResult:
        return ConnectionCheckResult(ok=True, provider="wordpress", message="ok", details={})

    async def fetch_content(self, *, include_drafts: bool = False) -> list[DiscoveredPageInput]:
        if self._error is not None:
            raise self._error
        return self._pages


class _FakeGsc:
    def __init__(self, rows: list[GscPerformanceRow] | None = None, error: Exception | None = None):
        self._rows = rows or []
        self._error = error
        self.calls: list[tuple[str, date, date]] = []

    async def test_connection(self, property_uri: str) -> ConnectionCheckResult:
        return ConnectionCheckResult(ok=True, provider="gsc", message="ok", details={})

    async def fetch_performance(
        self, property_uri: str, start_date: date, end_date: date
    ) -> list[GscPerformanceRow]:
        self.calls.append((property_uri, start_date, end_date))
        if self._error is not None:
            raise self._error
        return self._rows


def _make_integration(provider: str, config: dict[str, Any] | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        provider=provider,
        status="connected",
        config_json=config or {},
        last_checked_at=None,
        last_error=None,
    )


@pytest.mark.asyncio
async def test_wordpress_http_500_does_not_prevent_gsc_execution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync_mod.event_bus, "publish", AsyncMock())
    wp_int = _make_integration("wordpress", {"base_url": "https://shop.example"})
    gsc_int = _make_integration("gsc", {"property_uri": "sc-domain:shop.example"})
    svc, session, _, _, _, intel_repo, site = _build_service_harness(wp_int=wp_int, gsc_int=gsc_int)

    gsc = _FakeGsc(
        rows=[
            GscPerformanceRow(
                query="کفش کوهنوردی",
                page_url="https://shop.example/post-1/",
                metric_date=date(2026, 12, 10),
                clicks=12,
                impressions=120,
                ctr_percent=10.0,
                position=5.4,
            )
        ]
    )
    job = await svc.run_sync(
        session,  # type: ignore[arg-type]
        tenant_id="tenant_a",
        site_id="site_1",
        job_type="full_sync",
        cms_adapter=_FakeCms(error=RuntimeError("WordPress HTTP 500 on /wp-json/wp/v2/posts")),
        gsc_adapter=gsc,
    )

    assert job.status == "partial"
    assert len(gsc.calls) == 1
    assert job.items_discovered == 1
    assert job.items_upserted == 1
    assert site.last_sync_at is not None
    assert wp_int.status == "error"
    assert "HTTP 500" in (wp_int.last_error or "")
    assert gsc_int.status == "connected"
    assert gsc_int.last_error is None
    assert intel_repo.add_sync_history.await_count == 2


@pytest.mark.asyncio
async def test_wordpress_succeeds_and_gsc_fails_marks_partial(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync_mod.event_bus, "publish", AsyncMock())
    wp_int = _make_integration("wordpress", {"base_url": "https://shop.example"})
    gsc_int = _make_integration("gsc", {"property_uri": "sc-domain:shop.example"})
    svc, session, _, _, _, _, site = _build_service_harness(wp_int=wp_int, gsc_int=gsc_int)

    job = await svc.run_sync(
        session,  # type: ignore[arg-type]
        tenant_id="tenant_a",
        site_id="site_1",
        job_type="full_sync",
        cms_adapter=_FakeCms(pages=[_make_page_input()]),
        gsc_adapter=_FakeGsc(
            error=GscApiError(
                "GSC permission denied (HTTP 403)", status_code=403, error_kind="permission_denied"
            )
        ),
    )

    assert job.status == "partial"
    assert job.items_discovered == 1
    assert job.items_upserted == 1
    assert site.last_sync_at is not None
    assert wp_int.status == "connected"
    assert wp_int.last_error is None
    assert gsc_int.status == "error"
    assert "403" in (gsc_int.last_error or "")


@pytest.mark.asyncio
async def test_both_providers_fail_marks_failed_and_preserves_last_sync_at(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync_mod.event_bus, "publish", AsyncMock())
    wp_int = _make_integration("wordpress", {"base_url": "https://shop.example"})
    gsc_int = _make_integration("gsc", {"property_uri": "sc-domain:shop.example"})
    svc, session, _, _, _, _, site = _build_service_harness(wp_int=wp_int, gsc_int=gsc_int)

    job = await svc.run_sync(
        session,  # type: ignore[arg-type]
        tenant_id="tenant_a",
        site_id="site_1",
        job_type="full_sync",
        cms_adapter=_FakeCms(error=RuntimeError("WordPress HTTP 500")),
        gsc_adapter=_FakeGsc(
            error=GscApiError("GSC HTTP 503", status_code=503, error_kind="transient_server_error")
        ),
    )

    assert job.status == "failed"
    assert site.last_sync_at is None
    assert wp_int.status == "error"
    assert gsc_int.status == "error"
    assert job.error_message is not None
    assert "wordpress:" in job.error_message
    assert "gsc:" in job.error_message


@pytest.mark.asyncio
async def test_unconfigured_provider_is_warning_not_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync_mod.event_bus, "publish", AsyncMock())
    gsc_int = _make_integration("gsc", {"property_uri": "sc-domain:shop.example"})
    svc, session, _, _, _, intel_repo, site = _build_service_harness(wp_int=None, gsc_int=gsc_int)

    job = await svc.run_sync(
        session,  # type: ignore[arg-type]
        tenant_id="tenant_a",
        site_id="site_1",
        job_type="full_sync",
        cms_adapter=None,
        gsc_adapter=_FakeGsc(rows=[]),
    )

    assert job.status == "completed"
    assert job.items_discovered == 0
    assert job.items_upserted == 0
    assert site.last_sync_at is not None

    calls = [c.kwargs for c in intel_repo.add_sync_history.await_args_list]
    wp_hist = next(c for c in calls if c["provider"] == "wordpress")
    gsc_hist = next(c for c in calls if c["provider"] == "gsc")
    assert wp_hist["status"] == "warning"
    assert wp_hist["details"]["reason"] == "wordpress_not_configured"
    assert gsc_hist["status"] == "success"
    assert gsc_hist["details"]["empty"] is True


@pytest.mark.asyncio
async def test_rankmath_mapping_conflicts_use_savepoint_and_do_not_abort_gsc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync_mod.event_bus, "publish", AsyncMock())
    wp_int = _make_integration("wordpress", {"base_url": "https://shop.example"})
    gsc_int = _make_integration("gsc", {"property_uri": "sc-domain:shop.example"})
    svc, session, _, _, kw_repo, intel_repo, site = _build_service_harness(
        wp_int=wp_int, gsc_int=gsc_int
    )
    kw_repo.upsert_page_keyword = AsyncMock(
        side_effect=[
            ValidationConflictError("already has primary"),
            IntegrityError("stmt", {}, Exception("duplicate key")),
        ]
    )

    gsc = _FakeGsc(
        rows=[
            GscPerformanceRow(
                query="کفش",
                page_url="https://shop.example/other/",
                metric_date=date(2026, 12, 10),
                clicks=3,
                impressions=30,
                ctr_percent=10.0,
                position=8.0,
            )
        ]
    )
    job = await svc.run_sync(
        session,  # type: ignore[arg-type]
        tenant_id="tenant_a",
        site_id="site_1",
        job_type="full_sync",
        cms_adapter=_FakeCms(
            pages=[
                _make_page_input(
                    external_id="1", url="https://shop.example/p1/", focus_keyword="کلمه ۱"
                ),
                _make_page_input(
                    external_id="2", url="https://shop.example/p2/", focus_keyword="کلمه ۲"
                ),
            ]
        ),
        gsc_adapter=gsc,
    )

    assert job.status == "completed"
    assert session.savepoints_rolled_back == 2
    assert len(gsc.calls) == 1
    assert site.last_sync_at is not None
    wp_hist = next(
        c.kwargs
        for c in intel_repo.add_sync_history.await_args_list
        if c.kwargs["provider"] == "wordpress"
    )
    assert wp_hist["details"]["rankmath_mapping_conflicts"] == 2


@pytest.mark.asyncio
async def test_gsc_loop_eliminates_n_plus_one_page_keyword_queries(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sync_mod.event_bus, "publish", AsyncMock())
    page = SimpleNamespace(id="pg_1", url="https://shop.example/post-1/", title="Post 1")
    gsc_int = _make_integration(
        "gsc", {"property_uri": "sc-domain:shop.example", "default_days": 90}
    )
    svc, session, _, _, kw_repo, _, _ = _build_service_harness(
        gsc_int=gsc_int,
        pages_by_path={"/post-1": page},
        existing_links=[],
    )

    rows = [
        GscPerformanceRow(
            query="کلمه تکراری",
            page_url="https://shop.example/post-1/",
            metric_date=date(2026, 12, 1) + timedelta(days=i),
            clicks=5,
            impressions=50,
            ctr_percent=10.0,
            position=4.2,
        )
        for i in range(10)
    ]
    gsc = _FakeGsc(rows=rows)
    job = await svc.run_sync(
        session,  # type: ignore[arg-type]
        tenant_id="tenant_a",
        site_id="site_1",
        job_type="gsc_performance",
        gsc_adapter=gsc,
    )

    assert job.status == "completed"
    # Fetched ONCE for all 10 rows (no N+1)!
    assert kw_repo.list_page_keywords.await_count == 1
    # Suggested secondary link created ONCE (deduplicated in-memory)!
    assert kw_repo.upsert_page_keyword.await_count == 1
    # Respects configured default_days=90!
    _, s_dt, e_dt = gsc.calls[0]
    assert (e_dt - s_dt).days == 90
    assert job.period_start == s_dt
    assert job.period_end == e_dt


def test_resolve_gsc_date_range_and_secret_redaction() -> None:
    today = date(2026, 12, 21)
    s_default, e_default = resolve_gsc_date_range(
        period_start=None, period_end=None, configured_default_days=60, today=today
    )
    assert e_default == today - timedelta(days=GSC_DATA_LAG_DAYS)
    assert (e_default - s_default).days == 60

    s_exp, e_exp = resolve_gsc_date_range(
        period_start=date(2026, 1, 1),
        period_end=date(2026, 1, 31),
        configured_default_days=90,
        today=today,
    )
    assert s_exp == date(2026, 1, 1)
    assert e_exp == date(2026, 1, 31)

    leaked = RuntimeError(
        "Auth failed Bearer ya29.secret-token "
        "-----BEGIN PRIVATE KEY-----abc-----END PRIVATE KEY-----"
    )
    sanitized = _sanitize_error_message(leaked)
    assert "ya29.secret-token" not in sanitized
    assert "BEGIN PRIVATE KEY" not in sanitized
    assert "[REDACTED]" in sanitized
    assert "[REDACTED_PRIVATE_KEY]" in sanitized

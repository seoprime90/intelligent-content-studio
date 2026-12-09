"""FastAPI dependency wiring for repositories, adapters, and services."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from icpe.ai import (
    AIRequestLogger,
    CapabilityRegistry,
    ModelRegistry,
    ProviderHealthMonitor,
    ProviderRegistry,
    TaskProfileRegistry,
    TaskRouter,
    UsageTracker,
)
from icpe.config import Settings, get_settings
from icpe.db import get_auth_db
from icpe.integrations.nine_router import NineRouterAdapter
from icpe.integrations.object_storage import MinioObjectStorage, ObjectStorageBackend
from icpe.repositories import (
    ArticleRepository,
    AuthRepository,
    ContentPageRepository,
    ContentProjectRepository,
    IntelligenceRepository,
    KeywordRepository,
    SeoEnrichmentRepository,
    SiteRepository,
    TrustedSourceRepository,
    WordPressCapabilityRepository,
    WordPressSyncRepository,
    WorkflowRepository,
)
from icpe.repositories.media import MediaRepository
from icpe.repositories.wp_media import WordPressMediaRepository
from icpe.security import (
    AuthRateLimiter,
    BoundedArgon2idHasher,
    CredentialVault,
    Ed25519KeyRing,
    get_jwt_keyring,
    get_tenant_db,
)
from icpe.services.media_service import MediaService
from icpe.services.reports_service import ReportsService
from icpe.services.wp_discovery_service import WordPressDiscoveryService
from icpe.services.wp_media_service import WP_MEDIA_SYNC_WAKEUP_CHANNEL, WordPressMediaService
from icpe.services.wp_preflight_service import WpPreflightService
from icpe.services.wp_publish_service import WpPublishService
from icpe.services.wp_wakeup import WordPressWakeupBus

__all__ = ["get_tenant_db"]
from icpe.services import (
    AnalysisService,
    ApprovalService,
    ArticleService,
    AuthService,
    ClusteringService,
    ContentProjectService,
    DecisionIntelligenceService,
    IntentService,
    MappingService,
    SeoEnrichmentService,
    SyncService,
    WorkflowApprovalService,
    WorkflowService,
)
from icpe.services.tenant_governance_service import TenantGovernanceService
from icpe.services.tenant_settings_service import TenantSettingsService


def get_vault(settings: Annotated[Settings, Depends(get_settings)]) -> CredentialVault:
    allow_ephemeral = settings.icpe_env != "production"
    return CredentialVault(
        key=settings.icpe_credential_encryption_key,
        fallback_seed="icpe-dev-ephemeral-vault" if allow_ephemeral else "",
        allow_ephemeral=allow_ephemeral,
    )


def get_site_repo(vault: Annotated[CredentialVault, Depends(get_vault)]) -> SiteRepository:
    return SiteRepository(vault)


def get_content_repo() -> ContentPageRepository:
    return ContentPageRepository()


def get_keyword_repo() -> KeywordRepository:
    return KeywordRepository()


def get_intel_repo() -> IntelligenceRepository:
    return IntelligenceRepository()


def get_nine_router(settings: Annotated[Settings, Depends(get_settings)]) -> NineRouterAdapter:
    return NineRouterAdapter(
        base_url=settings.nine_router_base_url,
        api_key=settings.nine_router_api_key,
        default_model=settings.nine_router_default_model,
        timeout_seconds=settings.integration_timeout_seconds,
    )


def get_sync_service(
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
) -> SyncService:
    return SyncService(
        site_repo=site_repo,
        content_repo=content_repo,
        keyword_repo=keyword_repo,
        intel_repo=intel_repo,
    )


def get_mapping_service(
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
) -> MappingService:
    return MappingService(content_repo=content_repo, keyword_repo=keyword_repo)


def get_capability_registry() -> CapabilityRegistry:
    return CapabilityRegistry()


def get_provider_registry(
    vault: Annotated[CredentialVault, Depends(get_vault)],
    caps: Annotated[CapabilityRegistry, Depends(get_capability_registry)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ProviderRegistry:
    return ProviderRegistry(vault=vault, cap_registry=caps, settings=settings)


def get_model_registry(
    caps: Annotated[CapabilityRegistry, Depends(get_capability_registry)],
) -> ModelRegistry:
    return ModelRegistry(caps)


def get_task_profile_registry(
    providers: Annotated[ProviderRegistry, Depends(get_provider_registry)],
    models: Annotated[ModelRegistry, Depends(get_model_registry)],
) -> TaskProfileRegistry:
    return TaskProfileRegistry(providers, models)


def get_health_monitor() -> ProviderHealthMonitor:
    return ProviderHealthMonitor()


def get_usage_tracker() -> UsageTracker:
    return UsageTracker()


def get_task_router(
    providers: Annotated[ProviderRegistry, Depends(get_provider_registry)],
    profiles: Annotated[TaskProfileRegistry, Depends(get_task_profile_registry)],
    health: Annotated[ProviderHealthMonitor, Depends(get_health_monitor)],
    usage: Annotated[UsageTracker, Depends(get_usage_tracker)],
) -> TaskRouter:
    return TaskRouter(
        provider_registry=providers,
        profile_registry=profiles,
        health_monitor=health,
        usage_tracker=usage,
        request_logger=AIRequestLogger(),
    )


def get_decision_service(
    router: Annotated[TaskRouter, Depends(get_task_router)],
) -> DecisionIntelligenceService:
    return DecisionIntelligenceService(router)


def get_intent_service(
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
    llm: Annotated[NineRouterAdapter, Depends(get_nine_router)],
    decision_service: Annotated[DecisionIntelligenceService, Depends(get_decision_service)],
) -> IntentService:
    return IntentService(
        keyword_repo=keyword_repo,
        content_repo=content_repo,
        llm=llm,
        decision_service=decision_service,
    )


def get_clustering_service(
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
    intel_repo: Annotated[IntelligenceRepository, Depends(get_intel_repo)],
) -> ClusteringService:
    return ClusteringService(keyword_repo=keyword_repo, intel_repo=intel_repo)


def get_analysis_service(
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
    keyword_repo: Annotated[KeywordRepository, Depends(get_keyword_repo)],
) -> AnalysisService:
    return AnalysisService(content_repo=content_repo, keyword_repo=keyword_repo)


def get_approval_service() -> ApprovalService:
    return ApprovalService()


def get_content_project_repo() -> ContentProjectRepository:
    return ContentProjectRepository()


def get_content_project_service(
    project_repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
    content_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
    task_router: Annotated[TaskRouter, Depends(get_task_router)],
) -> ContentProjectService:
    return ContentProjectService(
        project_repo=project_repo,
        content_repo=content_repo,
        task_router=task_router,
    )


def get_article_repo() -> ArticleRepository:
    return ArticleRepository()


def get_article_service(
    project_repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
    article_repo: Annotated[ArticleRepository, Depends(get_article_repo)],
    task_router: Annotated[TaskRouter, Depends(get_task_router)],
) -> ArticleService:
    return ArticleService(
        project_repo=project_repo,
        article_repo=article_repo,
        task_router=task_router,
    )


def get_seo_repo() -> SeoEnrichmentRepository:
    return SeoEnrichmentRepository()


def get_trusted_source_repo() -> TrustedSourceRepository:
    return TrustedSourceRepository()


def get_seo_enrichment_service(
    project_repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
    article_repo: Annotated[ArticleRepository, Depends(get_article_repo)],
    seo_repo: Annotated[SeoEnrichmentRepository, Depends(get_seo_repo)],
    trusted_source_repo: Annotated[TrustedSourceRepository, Depends(get_trusted_source_repo)],
    content_page_repo: Annotated[ContentPageRepository, Depends(get_content_repo)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    task_router: Annotated[TaskRouter, Depends(get_task_router)],
) -> SeoEnrichmentService:
    return SeoEnrichmentService(
        project_repo=project_repo,
        article_repo=article_repo,
        seo_repo=seo_repo,
        trusted_source_repo=trusted_source_repo,
        content_page_repo=content_page_repo,
        site_repo=site_repo,
        task_router=task_router,
    )


def get_password_hasher(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> BoundedArgon2idHasher:
    hasher: BoundedArgon2idHasher | None = getattr(request.app.state, "password_hasher", None)
    if hasher is None:
        hasher = BoundedArgon2idHasher.from_settings(settings)
        request.app.state.password_hasher = hasher
    return hasher


def get_auth_rate_limiter(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
) -> AuthRateLimiter:
    limiter: AuthRateLimiter | None = getattr(request.app.state, "auth_rate_limiter", None)
    if limiter is None:
        limiter = AuthRateLimiter.from_settings(settings)
        request.app.state.auth_rate_limiter = limiter
    return limiter


def get_auth_repo(
    auth_db: Annotated[AsyncSession, Depends(get_auth_db)],
) -> AuthRepository:
    return AuthRepository(auth_db)


def get_auth_service(
    settings: Annotated[Settings, Depends(get_settings)],
    repo: Annotated[AuthRepository, Depends(get_auth_repo)],
    hasher: Annotated[BoundedArgon2idHasher, Depends(get_password_hasher)],
    keyring: Annotated[Ed25519KeyRing, Depends(get_jwt_keyring)],
    rate_limiter: Annotated[AuthRateLimiter, Depends(get_auth_rate_limiter)],
) -> AuthService:
    return AuthService(
        settings=settings,
        repo=repo,
        hasher=hasher,
        keyring=keyring,
        rate_limiter=rate_limiter,
    )


def get_wp_capability_repo() -> WordPressCapabilityRepository:
    return WordPressCapabilityRepository()


def get_wp_discovery_service(
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    capability_repo: Annotated[WordPressCapabilityRepository, Depends(get_wp_capability_repo)],
) -> WordPressDiscoveryService:
    return WordPressDiscoveryService(
        site_repo=site_repo,
        capability_repo=capability_repo,
    )


def get_wp_preflight_service(
    project_repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
    article_repo: Annotated[ArticleRepository, Depends(get_article_repo)],
    seo_repo: Annotated[SeoEnrichmentRepository, Depends(get_seo_repo)],
    trusted_source_repo: Annotated[TrustedSourceRepository, Depends(get_trusted_source_repo)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    capability_repo: Annotated[WordPressCapabilityRepository, Depends(get_wp_capability_repo)],
    media_repo: Annotated[MediaRepository, Depends(get_media_repo)],
    wp_media_repo: Annotated[WordPressMediaRepository, Depends(get_wp_media_repo)],
) -> WpPreflightService:
    return WpPreflightService(
        project_repo=project_repo,
        article_repo=article_repo,
        seo_repo=seo_repo,
        trusted_source_repo=trusted_source_repo,
        site_repo=site_repo,
        capability_repo=capability_repo,
        media_repo=media_repo,
        wp_media_repo=wp_media_repo,
    )


def get_wp_sync_repo() -> WordPressSyncRepository:
    return WordPressSyncRepository()


def get_wp_wakeup_bus() -> WordPressWakeupBus:
    return WordPressWakeupBus()


def get_wp_publish_service(
    project_repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
    article_repo: Annotated[ArticleRepository, Depends(get_article_repo)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    sync_repo: Annotated[WordPressSyncRepository, Depends(get_wp_sync_repo)],
    preflight_service: Annotated[WpPreflightService, Depends(get_wp_preflight_service)],
    wakeup_bus: Annotated[WordPressWakeupBus, Depends(get_wp_wakeup_bus)],
) -> WpPublishService:
    return WpPublishService(
        project_repo=project_repo,
        article_repo=article_repo,
        site_repo=site_repo,
        sync_repo=sync_repo,
        preflight_service=preflight_service,
        wakeup_bus=wakeup_bus,
    )


def get_tenant_governance_service(
    repo: Annotated[AuthRepository, Depends(get_auth_repo)],
    hasher: Annotated[BoundedArgon2idHasher, Depends(get_password_hasher)],
    rate_limiter: Annotated[AuthRateLimiter, Depends(get_auth_rate_limiter)],
) -> TenantGovernanceService:
    """Use only the auth database session for tenant governance operations."""
    return TenantGovernanceService(repo=repo, hasher=hasher, rate_limiter=rate_limiter)


def get_object_storage(
    settings: Annotated[Settings, Depends(get_settings)],
) -> ObjectStorageBackend:
    return MinioObjectStorage(
        endpoint=settings.minio_endpoint,
        access_key=settings.minio_access_key,
        secret_key=settings.minio_secret_key,
        use_ssl=settings.minio_use_ssl,
        region=settings.minio_region,
    )


def get_media_repo() -> MediaRepository:
    return MediaRepository()


def get_wp_media_repo() -> WordPressMediaRepository:
    return WordPressMediaRepository()


def get_wp_media_wakeup_bus() -> WordPressWakeupBus:
    return WordPressWakeupBus(channel=WP_MEDIA_SYNC_WAKEUP_CHANNEL)


def get_wp_media_service(
    media_repo: Annotated[MediaRepository, Depends(get_media_repo)],
    wp_media_repo: Annotated[WordPressMediaRepository, Depends(get_wp_media_repo)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    capability_repo: Annotated[WordPressCapabilityRepository, Depends(get_wp_capability_repo)],
    wakeup_bus: Annotated[WordPressWakeupBus, Depends(get_wp_media_wakeup_bus)],
) -> WordPressMediaService:
    return WordPressMediaService(
        media_repo=media_repo,
        wp_media_repo=wp_media_repo,
        site_repo=site_repo,
        capability_repo=capability_repo,
        wakeup_bus=wakeup_bus,
    )


def get_media_service(
    storage: Annotated[ObjectStorageBackend, Depends(get_object_storage)],
    media_repo: Annotated[MediaRepository, Depends(get_media_repo)],
    site_repo: Annotated[SiteRepository, Depends(get_site_repo)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> MediaService:
    return MediaService(
        storage=storage,
        media_repo=media_repo,
        site_repo=site_repo,
        settings=settings,
    )


def get_reports_service(
    settings: Annotated[Settings, Depends(get_settings)],
) -> ReportsService:
    return ReportsService(settings=settings)


def get_tenant_settings_service(
    settings: Annotated[Settings, Depends(get_settings)],
) -> TenantSettingsService:
    return TenantSettingsService(settings=settings)


WORKFLOW_WAKEUP_CHANNEL = "icpe:workflow:wakeup"


def get_workflow_repo() -> WorkflowRepository:
    return WorkflowRepository()


def get_workflow_wakeup_bus() -> WordPressWakeupBus:
    return WordPressWakeupBus(channel=WORKFLOW_WAKEUP_CHANNEL)


def get_workflow_service(
    workflow_repo: Annotated[WorkflowRepository, Depends(get_workflow_repo)],
    project_repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
) -> WorkflowService:
    return WorkflowService(
        workflow_repo=workflow_repo,
        project_repo=project_repo,
    )


def get_workflow_approval_service(
    workflow_repo: Annotated[WorkflowRepository, Depends(get_workflow_repo)],
    project_repo: Annotated[ContentProjectRepository, Depends(get_content_project_repo)],
    article_repo: Annotated[ArticleRepository, Depends(get_article_repo)],
    seo_repo: Annotated[SeoEnrichmentRepository, Depends(get_seo_repo)],
    project_svc: Annotated[ContentProjectService, Depends(get_content_project_service)],
    article_svc: Annotated[ArticleService, Depends(get_article_service)],
    seo_svc: Annotated[SeoEnrichmentService, Depends(get_seo_enrichment_service)],
    approval_svc: Annotated[ApprovalService, Depends(get_approval_service)],
    preflight_svc: Annotated[WpPreflightService, Depends(get_wp_preflight_service)],
) -> WorkflowApprovalService:
    return WorkflowApprovalService(
        workflow_repo=workflow_repo,
        project_repo=project_repo,
        article_repo=article_repo,
        seo_repo=seo_repo,
        project_svc=project_svc,
        article_svc=article_svc,
        seo_svc=seo_svc,
        approval_svc=approval_svc,
        preflight_svc=preflight_svc,
    )

"""Version 1 API router aggregation."""

from fastapi import APIRouter

from icpe.api.v1 import (
    ai,
    articles,
    auth,
    clusters,
    health,
    intelligence,
    intent,
    inventory,
    keywords,
    mappings,
    media,
    projects,
    reports,
    seo,
    sites,
    sync,
    tenants,
    wordpress,
    workflows,
    wp_media,
)

api_v1_router = APIRouter(prefix="/api/v1")
api_v1_router.include_router(health.router)
api_v1_router.include_router(auth.router)
api_v1_router.include_router(tenants.router)
api_v1_router.include_router(ai.router)
api_v1_router.include_router(sites.router)
api_v1_router.include_router(sync.router)
api_v1_router.include_router(inventory.router)
api_v1_router.include_router(keywords.router)
api_v1_router.include_router(mappings.router)
api_v1_router.include_router(intent.router)
api_v1_router.include_router(clusters.router)
api_v1_router.include_router(intelligence.router)
api_v1_router.include_router(projects.router)
api_v1_router.include_router(articles.router)
api_v1_router.include_router(seo.seo_router)
api_v1_router.include_router(seo.trusted_sources_router)
api_v1_router.include_router(wordpress.router)
api_v1_router.include_router(wordpress.project_router)
api_v1_router.include_router(wordpress.jobs_router)
api_v1_router.include_router(media.router)
api_v1_router.include_router(wp_media.site_router)
api_v1_router.include_router(wp_media.router)
api_v1_router.include_router(reports.router)
api_v1_router.include_router(workflows.workflows_router)
api_v1_router.include_router(workflows.workflow_runs_router)
api_v1_router.include_router(workflows.workflow_approvals_router)

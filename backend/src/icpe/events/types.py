"""Domain event constants for ICPE SEO Intelligence."""

from enum import StrEnum


class DomainEventType(StrEnum):
    SITE_CREATED = "site.created"
    SITE_SYNC_STARTED = "site.sync.started"
    SITE_SYNC_COMPLETED = "site.sync.completed"
    SITE_SYNC_FAILED = "site.sync.failed"
    CONTENT_DISCOVERED = "content.discovered"
    KEYWORD_DISCOVERED = "keyword.discovered"
    KEYWORD_MAPPING_SUGGESTED = "keyword.mapping.suggested"
    KEYWORD_MAPPING_APPROVED = "keyword.mapping.approved"
    INTENT_REVIEWED = "intent.reviewed"
    CLUSTER_UPDATED = "cluster.updated"
    CANNIBALIZATION_DETECTED = "cannibalization.detected"
    CONTENT_GAP_DETECTED = "content.gap.detected"
    CONTENT_BRIEF_CREATED = "content.brief.created"
    CONTENT_PROJECT_CREATED = "content.project.created"
    CONTENT_BRIEF_UPDATED = "content.brief.updated"
    CONTENT_BRIEF_SUBMITTED = "content.brief.submitted"
    CONTENT_BRIEF_APPROVED = "content.brief.approved"
    CONTENT_BRIEF_REJECTED = "content.brief.rejected"
    AI_CONFIG_UPDATED = "ai.config.updated"

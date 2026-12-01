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
    AI_CONFIG_UPDATED = "ai.config.updated"

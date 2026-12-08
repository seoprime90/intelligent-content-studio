import type { MediaAssetStatus } from "@/lib/api/icpeClient";

export interface MediaListFilters {
  siteId?: string | undefined;
  category?: string | undefined;
  status?: MediaAssetStatus | undefined;
  q?: string | undefined;
  limit: number;
  offset: number;
}

export const mediaKeys = {
  all: ["icpe", "media"] as const,
  lists: () => [...mediaKeys.all, "list"] as const,
  list: (filters: MediaListFilters) => [...mediaKeys.lists(), filters] as const,
  details: () => [...mediaKeys.all, "detail"] as const,
  detail: (assetId: string) => [...mediaKeys.details(), assetId] as const,
  wpMappings: (siteId: string) => ["icpe", "wp-media-mappings", siteId] as const,
  wpJob: (jobId: string) => ["icpe", "wp-media-job", jobId] as const,
};

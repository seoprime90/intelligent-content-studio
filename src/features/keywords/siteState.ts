import type { Site, SiteDashboardData, SiteId } from "@/types/domain";

/** Pure helpers for frontend demo site state. Not a security boundary. */
export function pickActiveSiteId(sites: Site[], current: SiteId | null): SiteId | null {
  const usable = sites.filter((s) => s.status === "active");
  if (current && usable.some((s) => s.siteId === current)) return current;
  return usable[0]?.siteId ?? null;
}

export function getSiteDashboard(
  all: Record<string, SiteDashboardData>,
  siteId: SiteId | null,
): SiteDashboardData | null {
  if (!siteId) return null;
  const d = all[siteId];
  if (!d || d.siteId !== siteId) return null;
  return {
    ...d,
    activity: d.activity.filter((a) => a.siteId === siteId),
    opportunities: d.opportunities.filter((o) => o.siteId === siteId),
  };
}

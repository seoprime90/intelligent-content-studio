import { createContext, useCallback, useContext, useMemo, useState, type ReactNode } from "react";
import { DEMO_SITES } from "@/mocks/keywordSites";
import type { Site, SiteId } from "@/types/domain";
import { pickActiveSiteId } from "./siteState";

/**
 * Active-site context for Keyword Intelligence routes. In-memory demo state only:
 * no persistence, no auth. Real tenant/site isolation must be enforced by FastAPI + PostgreSQL.
 */
interface SiteContextValue {
  sites: Site[];
  activeSiteId: SiteId | null;
  activeSite: Site | null;
  setActiveSiteId: (id: SiteId) => void;
  upsertSite: (site: Site) => void;
  setSiteStatus: (id: SiteId, status: Site["status"]) => void;
  markSynced: (id: SiteId, at: string) => void;
}

const Ctx = createContext<SiteContextValue | null>(null);

export function SiteProvider({ children }: { children: ReactNode }) {
  const [sites, setSites] = useState<Site[]>(DEMO_SITES);
  const [selected, setSelected] = useState<SiteId | null>(DEMO_SITES[0]?.siteId ?? null);
  const activeSiteId = pickActiveSiteId(sites, selected);

  const setActiveSiteId = useCallback((id: SiteId) => setSelected(id), []);
  const upsertSite = useCallback(
    (site: Site) =>
      setSites((prev) =>
        prev.some((s) => s.siteId === site.siteId)
          ? prev.map((s) => (s.siteId === site.siteId ? site : s))
          : [...prev, site],
      ),
    [],
  );
  const setSiteStatus = useCallback(
    (id: SiteId, status: Site["status"]) =>
      setSites((prev) => prev.map((s) => (s.siteId === id ? { ...s, status } : s))),
    [],
  );
  const markSynced = useCallback(
    (id: SiteId, at: string) =>
      setSites((prev) => prev.map((s) => (s.siteId === id ? { ...s, lastSyncAt: at } : s))),
    [],
  );

  const value = useMemo(
    () => ({
      sites,
      activeSiteId,
      activeSite: sites.find((s) => s.siteId === activeSiteId) ?? null,
      setActiveSiteId,
      upsertSite,
      setSiteStatus,
      markSynced,
    }),
    [sites, activeSiteId, setActiveSiteId, upsertSite, setSiteStatus, markSynced],
  );
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useSites() {
  const v = useContext(Ctx);
  if (!v) throw new Error("useSites must be used inside <SiteProvider>");
  return v;
}

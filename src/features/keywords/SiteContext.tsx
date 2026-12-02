import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useHydrated } from "@/hooks/use-hydrated";
import { AuthContext } from "@/features/auth/AuthContext";
import { isDemoModeAllowed } from "@/features/auth/demoPolicy";
import { icpeClient } from "@/lib/api/icpeClient";
import { DEMO_SITES } from "@/mocks/keywordSites";
import type { DataSourceMode, Site, SiteId } from "@/types/domain";
import { pickActiveSiteId } from "./siteState";

/**
 * Active-site context for Keyword Intelligence routes.
 * Automatically switches to live FastAPI mode when /api/v1/health is reachable;
 * otherwise falls back to clearly labelled demo data (never pretending demo is live).
 * Real tenant/site isolation is enforced by FastAPI + PostgreSQL.
 */
interface SiteContextValue {
  mode: DataSourceMode;
  backendReachable: boolean;
  sites: Site[];
  activeSiteId: SiteId | null;
  activeSite: Site | null;
  setActiveSiteId: (id: SiteId) => void;
  upsertSite: (site: Site) => Promise<void>;
  setSiteStatus: (id: SiteId, status: Site["status"]) => Promise<void>;
  markSynced: (id: SiteId, at: string) => void;
  refreshSites: () => Promise<void>;
}

const Ctx = createContext<SiteContextValue | null>(null);

export function SiteProvider({ children }: { children: ReactNode }) {
  const hydrated = useHydrated();
  const auth = useContext(AuthContext);
  const isAuthReady = auth
    ? hydrated && auth.status === "authenticated" && !auth.mustChangePassword
    : hydrated;
  const allowDemo = isDemoModeAllowed();
  const queryClient = useQueryClient();
  const [demoSites, setDemoSites] = useState<Site[]>(() => (allowDemo ? DEMO_SITES : []));
  const [selected, setSelected] = useState<SiteId | null>(() =>
    allowDemo ? (DEMO_SITES[0]?.siteId ?? null) : null,
  );

  const healthQuery = useQuery({
    queryKey: ["icpe", "health"],
    queryFn: () => icpeClient.health(),
    enabled: isAuthReady,
    retry: false,
    staleTime: 20_000,
    refetchOnWindowFocus: false,
  });

  const backendReachable =
    isAuthReady && healthQuery.isSuccess && healthQuery.data?.database === "ok";
  const mode: DataSourceMode = backendReachable || !allowDemo ? "live" : "demo";

  const liveSitesQuery = useQuery({
    queryKey: ["icpe", "sites"],
    queryFn: () => icpeClient.listSites(),
    enabled: backendReachable,
    staleTime: 10_000,
    refetchOnWindowFocus: false,
  });

  const sites = useMemo(
    () => (mode === "live" ? (liveSitesQuery.data ?? []) : demoSites),
    [mode, liveSitesQuery.data, demoSites],
  );

  useEffect(() => {
    if (mode === "live" && sites.length > 0 && !sites.some((s) => s.siteId === selected)) {
      const firstActive =
        sites.find((s) => s.status === "active")?.siteId ?? sites[0]?.siteId ?? null;
      setSelected(firstActive);
    }
  }, [mode, sites, selected]);

  const activeSiteId = pickActiveSiteId(sites, selected);

  const setActiveSiteId = useCallback((id: SiteId) => setSelected(id), []);

  const refreshSites = useCallback(async () => {
    await queryClient.invalidateQueries({ queryKey: ["icpe", "sites"] });
  }, [queryClient]);

  const upsertSite = useCallback(
    async (site: Site) => {
      if (mode === "live") {
        const exists = sites.some((s) => s.siteId === site.siteId);
        if (exists) {
          await icpeClient.updateSite(site.siteId, { name: site.name, domain: site.domain });
        } else {
          const created = await icpeClient.createSite({ name: site.name, domain: site.domain });
          setSelected(created.siteId);
        }
        await refreshSites();
        return;
      }
      setDemoSites((prev) =>
        prev.some((s) => s.siteId === site.siteId)
          ? prev.map((s) => (s.siteId === site.siteId ? site : s))
          : [...prev, site],
      );
    },
    [mode, sites, refreshSites],
  );

  const setSiteStatus = useCallback(
    async (id: SiteId, status: Site["status"]) => {
      if (mode === "live") {
        await icpeClient.updateSite(id, { status });
        await refreshSites();
        return;
      }
      setDemoSites((prev) => prev.map((s) => (s.siteId === id ? { ...s, status } : s)));
    },
    [mode, refreshSites],
  );

  const markSynced = useCallback(
    (id: SiteId, at: string) => {
      if (mode === "live") {
        void refreshSites();
        return;
      }
      setDemoSites((prev) => prev.map((s) => (s.siteId === id ? { ...s, lastSyncAt: at } : s)));
    },
    [mode, refreshSites],
  );

  const value = useMemo(
    () => ({
      mode,
      backendReachable,
      sites,
      activeSiteId,
      activeSite: sites.find((s) => s.siteId === activeSiteId) ?? null,
      setActiveSiteId,
      upsertSite,
      setSiteStatus,
      markSynced,
      refreshSites,
    }),
    [
      mode,
      backendReachable,
      sites,
      activeSiteId,
      setActiveSiteId,
      upsertSite,
      setSiteStatus,
      markSynced,
      refreshSites,
    ],
  );

  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function SiteHydrationGate({ children }: { children: ReactNode }) {
  const hydrated = useHydrated();
  const allowDemo = isDemoModeAllowed();
  const parent = useSites();
  const gatedValue = useMemo<SiteContextValue>(
    () =>
      hydrated
        ? parent
        : {
            ...parent,
            mode: allowDemo ? "demo" : "live",
            backendReachable: false,
            sites: allowDemo ? DEMO_SITES : [],
            activeSiteId: allowDemo ? (DEMO_SITES[0]?.siteId ?? null) : null,
            activeSite: allowDemo ? (DEMO_SITES[0] ?? null) : null,
          },
    [hydrated, allowDemo, parent],
  );
  return <Ctx.Provider value={gatedValue}>{children}</Ctx.Provider>;
}

export function useSites() {
  const v = useContext(Ctx);
  if (!v) throw new Error("useSites must be used inside <SiteProvider>");
  return v;
}

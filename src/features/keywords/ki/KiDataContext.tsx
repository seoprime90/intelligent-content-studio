import { createContext, useCallback, useContext, useMemo, useReducer, type ReactNode } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { icpeClient } from "@/lib/api/icpeClient";
import { useSites } from "../SiteContext";
import {
  selectWorkspace,
  storeReducer,
  type KiAction,
  type KiStore,
  type SiteWorkspace,
} from "./kiReducers";

/**
 * Site-keyed Keyword Intelligence workspace provider.
 * Uses FastAPI + PostgreSQL when mode === "live", or in-memory demo reducers when mode === "demo".
 */
const Ctx = createContext<{
  store: KiStore;
  dispatch: (e: { siteId: string; action: KiAction }) => void;
} | null>(null);

export function KiDataProvider({ children }: { children: ReactNode }) {
  const [store, dispatch] = useReducer(storeReducer, {});
  const value = useMemo(() => ({ store, dispatch }), [store]);
  return <Ctx.Provider value={value}>{children}</Ctx.Provider>;
}

export function useKiWorkspace() {
  const v = useContext(Ctx);
  if (!v) throw new Error("useKiWorkspace must be used inside <KiDataProvider>");
  const { mode, activeSiteId, activeSite } = useSites();
  const { store, dispatch } = v;
  const queryClient = useQueryClient();

  const liveEnabled = mode === "live" && Boolean(activeSiteId);

  const invQ = useQuery({
    queryKey: ["icpe", "inventory", activeSiteId],
    queryFn: () => icpeClient.listInventory(activeSiteId!),
    enabled: liveEnabled,
  });
  const kwQ = useQuery({
    queryKey: ["icpe", "keywords", activeSiteId],
    queryFn: () => icpeClient.listKeywords(activeSiteId!),
    enabled: liveEnabled,
  });
  const intentQ = useQuery({
    queryKey: ["icpe", "intents", activeSiteId],
    queryFn: () => icpeClient.listIntents(activeSiteId!),
    enabled: liveEnabled,
  });
  const clusterQ = useQuery({
    queryKey: ["icpe", "clusters", activeSiteId],
    queryFn: () => icpeClient.getClusterWorkspace(activeSiteId!),
    enabled: liveEnabled,
  });

  const liveWs: SiteWorkspace | null = useMemo(() => {
    if (!liveEnabled || !activeSiteId) return null;
    if (invQ.isLoading || kwQ.isLoading || intentQ.isLoading || clusterQ.isLoading) return null;
    return {
      siteId: activeSiteId,
      tenantId: activeSite?.tenantId ?? "",
      inventory: invQ.data ?? [],
      keywords: kwQ.data ?? [],
      intents: intentQ.data ?? [],
      clusters: clusterQ.data?.clusters ?? [],
      version: clusterQ.data?.version ?? 1,
      history: clusterQ.data?.history ?? [],
      past: clusterQ.data?.history.length ? [{ clusters: [], keywords: [] }] : [],
    };
  }, [
    liveEnabled,
    activeSiteId,
    activeSite?.tenantId,
    invQ.isLoading,
    invQ.data,
    kwQ.isLoading,
    kwQ.data,
    intentQ.isLoading,
    intentQ.data,
    clusterQ.isLoading,
    clusterQ.data,
  ]);

  const demoWs = useMemo(() => selectWorkspace(store, activeSiteId), [store, activeSiteId]);
  const ws = mode === "live" ? liveWs : demoWs;
  const isLoading =
    liveEnabled && (invQ.isLoading || kwQ.isLoading || intentQ.isLoading || clusterQ.isLoading);

  const refreshLive = useCallback(async () => {
    if (!activeSiteId) return;
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["icpe", "inventory", activeSiteId] }),
      queryClient.invalidateQueries({ queryKey: ["icpe", "keywords", activeSiteId] }),
      queryClient.invalidateQueries({ queryKey: ["icpe", "intents", activeSiteId] }),
      queryClient.invalidateQueries({ queryKey: ["icpe", "clusters", activeSiteId] }),
    ]);
  }, [activeSiteId, queryClient]);

  const act = useCallback(
    (action: KiAction) => {
      if (!activeSiteId) return;
      if (mode !== "live") {
        dispatch({ siteId: activeSiteId, action });
        return;
      }

      const run = async () => {
        switch (action.type) {
          case "kwStatus":
            await icpeClient.updateKeywordStatus(activeSiteId, action.id, action.status);
            break;
          case "intentApprove":
            await icpeClient.approveIntents(activeSiteId, action.ids);
            break;
          case "intentOverride":
            await icpeClient.overrideIntent(activeSiteId, action.id, action.intent, action.note);
            break;
          case "intentReset":
            await icpeClient.resetIntent(activeSiteId, action.id);
            break;
          case "clusterMove":
            await icpeClient.moveClusterKeyword(activeSiteId, action.keywordId, action.toClusterId);
            break;
          case "clusterMerge":
            await icpeClient.mergeClusters(activeSiteId, action.ids, action.name);
            break;
          case "clusterSplit":
            await icpeClient.splitCluster(
              activeSiteId,
              action.clusterId,
              action.keywordIds,
              action.name,
            );
            break;
          case "clusterCreate":
            await icpeClient.createCluster(activeSiteId, action.name, action.primaryTopic);
            break;
          case "clusterEdit":
            await icpeClient.editCluster(activeSiteId, action.id, action.name, action.primaryTopic);
            break;
          case "clusterStatus":
            await icpeClient.updateClusterStatus(activeSiteId, action.id, action.status);
            break;
          case "clusterUndo":
            await icpeClient.undoCluster(activeSiteId);
            break;
        }
        await refreshLive();
      };
      void run();
    },
    [activeSiteId, mode, dispatch, refreshLive],
  );

  return { mode, isLoading, siteId: activeSiteId, ws, act, refreshLive };
}

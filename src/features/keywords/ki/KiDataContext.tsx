import { createContext, useCallback, useContext, useMemo, useReducer, type ReactNode } from "react";
import { useSites } from "../SiteContext";
import { selectWorkspace, storeReducer, type KiAction, type KiStore } from "./kiReducers";

/** Site-keyed UI-02 demo store. In memory only — resets on reload. Not access control. */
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
  const { activeSiteId } = useSites();
  const { store, dispatch } = v;
  const ws = useMemo(() => selectWorkspace(store, activeSiteId), [store, activeSiteId]);
  const act = useCallback(
    (action: KiAction) => {
      if (activeSiteId) dispatch({ siteId: activeSiteId, action });
    },
    [activeSiteId, dispatch],
  );
  return { siteId: activeSiteId, ws, act };
}

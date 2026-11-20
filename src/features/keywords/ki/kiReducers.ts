/**
 * Pure reducers for UI-02 demo state. State is keyed by siteId so edits never cross sites.
 * In-memory only; not a security boundary.
 */
import { faNumber } from "@/lib/format";
import { DEMO_KI_DATA, type KiSiteData } from "@/mocks/keywordIntelligence";
import type {
  ClusterHistoryEntry,
  ClusterStatus,
  IntentClassification,
  KeywordStatus,
  SearchIntent,
  SiteId,
  TopicCluster,
} from "@/types/domain";

interface Snapshot {
  clusters: TopicCluster[];
  keywords: KiSiteData["keywords"];
}

export interface SiteWorkspace extends KiSiteData {
  siteId: SiteId;
  tenantId: string;
  version: number;
  history: ClusterHistoryEntry[];
  past: Snapshot[];
}

export type KiStore = Record<SiteId, SiteWorkspace>;

export type KiAction =
  | { type: "kwStatus"; id: string; status: KeywordStatus }
  | { type: "intentApprove"; ids: string[] }
  | { type: "intentOverride"; id: string; intent: SearchIntent; note: string }
  | { type: "intentReset"; id: string }
  | { type: "clusterMove"; keywordId: string; toClusterId: string; at: string }
  | { type: "clusterMerge"; ids: string[]; name: string; at: string }
  | { type: "clusterSplit"; clusterId: string; keywordIds: string[]; name: string; at: string }
  | { type: "clusterCreate"; name: string; primaryTopic: string; at: string }
  | { type: "clusterEdit"; id: string; name: string; primaryTopic: string; at: string }
  | { type: "clusterStatus"; id: string; status: ClusterStatus; at: string }
  | { type: "clusterUndo" };

export function initWorkspace(siteId: SiteId): SiteWorkspace | null {
  const d = DEMO_KI_DATA[siteId];
  if (!d) return null;
  const tenantId = d.clusters[0]?.tenantId ?? d.inventory[0]?.tenantId ?? "";
  return { ...structuredClone(d), siteId, tenantId, version: 1, history: [], past: [] };
}

/** Returns the site's workspace with a defensive siteId guard on every collection. */
export function selectWorkspace(store: KiStore, siteId: SiteId | null): SiteWorkspace | null {
  if (!siteId) return null;
  const ws = store[siteId] ?? initWorkspace(siteId);
  if (!ws || ws.siteId !== siteId) return null;
  const own = <T extends { siteId: string }>(xs: T[]) => xs.filter((x) => x.siteId === siteId);
  return {
    ...ws,
    inventory: own(ws.inventory),
    keywords: own(ws.keywords),
    intents: own(ws.intents),
    clusters: own(ws.clusters),
    history: own(ws.history),
  };
}

function nextClusterId(ws: SiteWorkspace) {
  const prefix = ws.clusters[0]?.id.split("-cl-")[0] ?? ws.siteId;
  let n = ws.clusters.length + 1;
  while (ws.clusters.some((c) => c.id === `${prefix}-cl-${String(n).padStart(3, "0")}`)) n++;
  return `${prefix}-cl-${String(n).padStart(3, "0")}`;
}

/** Commit a cluster change: snapshot, bump version, log history. */
function commit(
  ws: SiteWorkspace,
  clusters: TopicCluster[],
  keywords: SiteWorkspace["keywords"],
  action: ClusterHistoryEntry["action"],
  summary: string,
  at: string,
): SiteWorkspace {
  const version = ws.version + 1;
  return {
    ...ws,
    clusters,
    keywords,
    version,
    past: [...ws.past, { clusters: ws.clusters, keywords: ws.keywords }],
    history: [
      { version, siteId: ws.siteId, tenantId: ws.tenantId, action, summary, at },
      ...ws.history,
    ],
  };
}

export function workspaceReducer(ws: SiteWorkspace, a: KiAction): SiteWorkspace {
  switch (a.type) {
    case "kwStatus":
      return {
        ...ws,
        keywords: ws.keywords.map((k) => (k.id === a.id ? { ...k, status: a.status } : k)),
      };
    case "intentApprove":
      return {
        ...ws,
        intents: ws.intents.map((i) =>
          a.ids.includes(i.id) && i.review === "suggested" ? { ...i, review: "approved" } : i,
        ),
      };
    case "intentOverride":
      if (!a.note.trim()) return ws;
      return {
        ...ws,
        intents: ws.intents.map((i) =>
          i.id === a.id && a.intent !== i.suggested
            ? { ...i, review: "overridden", finalIntent: a.intent, overrideNote: a.note.trim() }
            : i,
        ),
      };
    case "intentReset":
      return {
        ...ws,
        intents: ws.intents.map((i): IntentClassification => {
          if (i.id !== a.id) return i;
          const { overrideNote: _drop, ...rest } = i;
          return { ...rest, review: "suggested", finalIntent: i.suggested };
        }),
      };
    case "clusterMove": {
      const kw = ws.keywords.find((k) => k.id === a.keywordId);
      const to = ws.clusters.find((c) => c.id === a.toClusterId);
      if (!kw || !to || kw.clusterId === to.id) return ws;
      const clusters = ws.clusters.map((c) =>
        c.id === to.id
          ? { ...c, keywordIds: [...c.keywordIds, kw.id] }
          : { ...c, keywordIds: c.keywordIds.filter((id) => id !== kw.id) },
      );
      const keywords = ws.keywords.map((k) => (k.id === kw.id ? { ...k, clusterId: to.id } : k));
      return commit(ws, clusters, keywords, "move", `«${kw.keyword}» → ${to.name}`, a.at);
    }
    case "clusterMerge": {
      const ids = [...new Set(a.ids)].filter((id) => ws.clusters.some((c) => c.id === id));
      if (ids.length < 2 || !a.name.trim()) return ws;
      const targetId = ids[0]!;
      const rest = ids.slice(1);
      const merged = ws.clusters.filter((c) => ids.includes(c.id)).flatMap((c) => c.keywordIds);
      const clusters = ws.clusters
        .filter((c) => !rest.includes(c.id))
        .map((c) =>
          c.id === targetId
            ? { ...c, name: a.name.trim(), keywordIds: merged, status: "suggested" as const }
            : c,
        );
      const keywords = ws.keywords.map((k) =>
        k.clusterId && rest.includes(k.clusterId) ? { ...k, clusterId: targetId } : k,
      );
      return commit(
        ws,
        clusters,
        keywords,
        "merge",
        `ادغام ${faNumber(ids.length)} خوشه در «${a.name.trim()}»`,
        a.at,
      );
    }
    case "clusterSplit": {
      const src = ws.clusters.find((c) => c.id === a.clusterId);
      if (!src || !a.name.trim()) return ws;
      const moving = a.keywordIds.filter((id) => src.keywordIds.includes(id));
      if (moving.length === 0 || moving.length === src.keywordIds.length) return ws;
      const id = nextClusterId(ws);
      const clusters: TopicCluster[] = [
        ...ws.clusters.map((c) =>
          c.id === src.id
            ? { ...c, keywordIds: c.keywordIds.filter((k) => !moving.includes(k)) }
            : c,
        ),
        {
          id,
          siteId: ws.siteId,
          tenantId: ws.tenantId,
          name: a.name.trim(),
          primaryTopic: src.primaryTopic,
          keywordIds: moving,
          confidence: src.confidence,
          status: "suggested",
        },
      ];
      const keywords = ws.keywords.map((k) =>
        moving.includes(k.id) ? { ...k, clusterId: id } : k,
      );
      return commit(
        ws,
        clusters,
        keywords,
        "split",
        `جداسازی ${faNumber(moving.length)} کلمه از «${src.name}»`,
        a.at,
      );
    }
    case "clusterCreate": {
      if (!a.name.trim()) return ws;
      const c: TopicCluster = {
        id: nextClusterId(ws),
        siteId: ws.siteId,
        tenantId: ws.tenantId,
        name: a.name.trim(),
        primaryTopic: a.primaryTopic.trim() || a.name.trim(),
        keywordIds: [],
        confidence: 0,
        status: "suggested",
      };
      return commit(
        ws,
        [...ws.clusters, c],
        ws.keywords,
        "create",
        `خوشه «${c.name}» ساخته شد`,
        a.at,
      );
    }
    case "clusterEdit": {
      const c = ws.clusters.find((x) => x.id === a.id);
      if (!c || !a.name.trim()) return ws;
      const clusters = ws.clusters.map((x) =>
        x.id === a.id ? { ...x, name: a.name.trim(), primaryTopic: a.primaryTopic.trim() } : x,
      );
      return commit(ws, clusters, ws.keywords, "edit", `ویرایش «${a.name.trim()}»`, a.at);
    }
    case "clusterStatus": {
      const c = ws.clusters.find((x) => x.id === a.id);
      if (!c || c.status === a.status) return ws;
      const clusters = ws.clusters.map((x) => (x.id === a.id ? { ...x, status: a.status } : x));
      return commit(ws, clusters, ws.keywords, "status", `وضعیت «${c.name}» تغییر کرد`, a.at);
    }
    case "clusterUndo": {
      const prev = ws.past.at(-1);
      if (!prev) return ws;
      return {
        ...ws,
        clusters: prev.clusters,
        keywords: prev.keywords,
        past: ws.past.slice(0, -1),
        history: ws.history.slice(1),
        version: ws.version - 1,
      };
    }
  }
}

export function storeReducer(store: KiStore, e: { siteId: SiteId; action: KiAction }): KiStore {
  const ws = store[e.siteId] ?? initWorkspace(e.siteId);
  if (!ws) return store;
  const next = workspaceReducer(ws, e.action);
  return next === store[e.siteId] ? store : { ...store, [e.siteId]: next };
}

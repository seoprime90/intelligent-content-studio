import { QueryClient } from "@tanstack/react-query";
import { createRouter, rootRouteId } from "@tanstack/react-router";
import { describe, expect, it } from "vitest";
import { routeTree } from "@/routeTree.gen";
import { KEYWORD_SUBNAV } from "@/config/navigation";
import { DEMO_KI_DATA } from "@/mocks/keywordIntelligence";
import {
  initWorkspace,
  selectWorkspace,
  storeReducer,
  workspaceReducer,
  type KiStore,
  type SiteWorkspace,
} from "@/features/keywords/ki/kiReducers";
import { queryRows } from "@/features/keywords/ki/tableQuery";

const AT = "2026-11-20T08:00:00Z";
const shop = () => initWorkspace("site-shop") as SiteWorkspace;
const clusterOf = (ws: SiteWorkspace, kw: string) =>
  ws.clusters.filter((c) => c.keywordIds.includes(kw)).map((c) => c.id);

describe("UI-02 navigation", () => {
  it("keyword sub-navigation has the 7 sections and each route exists", () => {
    expect(KEYWORD_SUBNAV.map((i) => i.to)).toEqual([
      "/keywords",
      "/keywords/sites",
      "/keywords/inventory",
      "/keywords/database",
      "/keywords/intent",
      "/keywords/clusters",
      "/keywords/opportunities",
    ]);
    const router = createRouter({ routeTree, context: { queryClient: new QueryClient() } });
    for (const i of KEYWORD_SUBNAV)
      expect(router.matchRoutes(i.to).at(-1)?.routeId).not.toBe(rootRouteId);
  });
});

describe("UI-02 demo data", () => {
  it("every record has siteId/tenantId of its site, ids are unique, references stay in-site", () => {
    const ids = new Set<string>();
    for (const [siteId, d] of Object.entries(DEMO_KI_DATA)) {
      const all = [...d.inventory, ...d.keywords, ...d.intents, ...d.clusters];
      for (const r of all) {
        expect(r.siteId).toBe(siteId);
        expect(r.tenantId).toBeTruthy();
        expect(ids.has(r.id)).toBe(false);
        ids.add(r.id);
      }
      const kw = new Set(d.keywords.map((k) => k.id));
      const ct = new Set(d.inventory.map((c) => c.id));
      for (const k of d.keywords) {
        if (k.contentId) expect(ct.has(k.contentId)).toBe(true);
        expect(d.clusters.find((c) => c.id === k.clusterId)?.keywordIds).toContain(k.id);
      }
      for (const c of d.clusters) for (const id of c.keywordIds) expect(kw.has(id)).toBe(true);
    }
  });
  it("never fabricates search volume", () => {
    for (const d of Object.values(DEMO_KI_DATA))
      for (const k of d.keywords) expect(k.searchVolume).toBeNull();
  });
  it("a site without demo data has no workspace", () => {
    expect(initWorkspace("site-new")).toBeNull();
  });
});

describe("site isolation", () => {
  it("selecting a site only returns that site's records", () => {
    const ws = selectWorkspace({}, "site-blog")!;
    for (const r of [...ws.inventory, ...ws.keywords, ...ws.intents, ...ws.clusters])
      expect(r.siteId).toBe("site-blog");
  });
  it("an edit on one site is not visible on another and survives switching back", () => {
    const kwId = DEMO_KI_DATA["site-shop"]!.keywords[0]!.id;
    let store: KiStore = {};
    store = storeReducer(store, {
      siteId: "site-shop",
      action: { type: "kwStatus", id: kwId, status: "ignored" },
    });
    expect(selectWorkspace(store, "site-blog")!.keywords.some((k) => k.id === kwId)).toBe(false);
    expect(selectWorkspace(store, "site-shop")!.keywords.find((k) => k.id === kwId)!.status).toBe(
      "ignored",
    );
  });
  it("an action targeting another site's id changes nothing", () => {
    const blogKw = DEMO_KI_DATA["site-blog"]!.keywords[0]!.id;
    const ws = shop();
    expect(
      workspaceReducer(ws, { type: "kwStatus", id: blogKw, status: "ignored" }).keywords,
    ).toEqual(ws.keywords);
  });
});

describe("tableQuery", () => {
  const rows = [
    { n: "b", v: 2 },
    { n: "a", v: 3 },
    { n: "c", v: 1 },
  ];
  it("combines search and filters", () => {
    expect(
      queryRows(rows, {
        search: "a",
        searchText: (r) => r.n,
        filters: [(r) => r.v > 2],
        page: 1,
        pageSize: 10,
      }).total,
    ).toBe(1);
    expect(
      queryRows(rows, {
        search: "a",
        searchText: (r) => r.n,
        filters: [(r) => r.v < 2],
        page: 1,
        pageSize: 10,
      }).total,
    ).toBe(0);
  });
  it("sorts both directions and paginates with clamped page", () => {
    expect(
      queryRows(rows, { sortValue: (r) => r.v, sortDir: "asc", page: 1, pageSize: 10 }).rows.map(
        (r) => r.v,
      ),
    ).toEqual([1, 2, 3]);
    const p = queryRows(rows, { sortValue: (r) => r.v, sortDir: "desc", page: 9, pageSize: 2 });
    expect(p.page).toBe(2);
    expect(p.rows.map((r) => r.v)).toEqual([1]);
  });
});

describe("intent review", () => {
  it("override requires a reason and a different intent; reset restores suggestion", () => {
    const ws = shop();
    const i = ws.intents.find((x) => x.suggested !== "navigational")!;
    expect(
      workspaceReducer(ws, { type: "intentOverride", id: i.id, intent: "navigational", note: " " }),
    ).toBe(ws);
    const same = workspaceReducer(ws, {
      type: "intentOverride",
      id: i.id,
      intent: i.suggested,
      note: "x",
    });
    expect(same.intents.find((x) => x.id === i.id)!.review).toBe(i.review);
    const ov = workspaceReducer(ws, {
      type: "intentOverride",
      id: i.id,
      intent: "navigational",
      note: "برند",
    });
    const o = ov.intents.find((x) => x.id === i.id)!;
    expect([o.review, o.finalIntent, o.overrideNote]).toEqual([
      "overridden",
      "navigational",
      "برند",
    ]);
    const r = workspaceReducer(ov, { type: "intentReset", id: i.id }).intents.find(
      (x) => x.id === i.id,
    )!;
    expect([r.review, r.finalIntent]).toEqual(["suggested", i.suggested]);
  });
  it("bulk approve only touches selected suggested rows", () => {
    const ws = shop();
    const pending = ws.intents.filter((x) => x.review === "suggested");
    const next = workspaceReducer(ws, { type: "intentApprove", ids: [pending[0]!.id] });
    expect(next.intents.filter((x) => x.review === "approved").length).toBe(
      ws.intents.filter((x) => x.review === "approved").length + 1,
    );
  });
});

describe("cluster operations", () => {
  it("move keeps a keyword in exactly one cluster and bumps version", () => {
    const ws = shop();
    const kw = ws.clusters[0]!.keywordIds[0]!;
    const next = workspaceReducer(ws, {
      type: "clusterMove",
      keywordId: kw,
      toClusterId: ws.clusters[1]!.id,
      at: AT,
    });
    expect(clusterOf(next, kw)).toEqual([ws.clusters[1]!.id]);
    expect(next.keywords.find((k) => k.id === kw)!.clusterId).toBe(ws.clusters[1]!.id);
    expect(next.version).toBe(2);
    expect(next.history[0]!.action).toBe("move");
  });
  it("merge needs at least 2 clusters and keeps all keywords", () => {
    const ws = shop();
    const a = ws.clusters[0]!;
    const b = ws.clusters[1]!;
    expect(workspaceReducer(ws, { type: "clusterMerge", ids: [a.id], name: "x", at: AT })).toBe(ws);
    const next = workspaceReducer(ws, {
      type: "clusterMerge",
      ids: [a.id, b.id],
      name: "ادغام",
      at: AT,
    });
    expect(next.clusters.length).toBe(ws.clusters.length - 1);
    expect(next.clusters.find((c) => c.id === a.id)!.keywordIds.length).toBe(
      a.keywordIds.length + b.keywordIds.length,
    );
    for (const k of next.keywords) expect(clusterOf(next, k.id)).toEqual([k.clusterId]);
  });
  it("split refuses to move none or all keywords", () => {
    const ws = shop();
    const c = ws.clusters[0]!;
    expect(
      workspaceReducer(ws, {
        type: "clusterSplit",
        clusterId: c.id,
        keywordIds: [],
        name: "n",
        at: AT,
      }),
    ).toBe(ws);
    expect(
      workspaceReducer(ws, {
        type: "clusterSplit",
        clusterId: c.id,
        keywordIds: c.keywordIds,
        name: "n",
        at: AT,
      }),
    ).toBe(ws);
    const next = workspaceReducer(ws, {
      type: "clusterSplit",
      clusterId: c.id,
      keywordIds: c.keywordIds.slice(0, 2),
      name: "n",
      at: AT,
    });
    expect(next.clusters.length).toBe(ws.clusters.length + 1);
    expect(next.clusters.at(-1)!.keywordIds).toEqual(c.keywordIds.slice(0, 2));
    expect(new Set(next.clusters.map((x) => x.id)).size).toBe(next.clusters.length);
  });
  it("undo restores the previous version", () => {
    const ws = shop();
    const created = workspaceReducer(ws, {
      type: "clusterCreate",
      name: "تازه",
      primaryTopic: "",
      at: AT,
    });
    expect(created.clusters.length).toBe(ws.clusters.length + 1);
    const undone = workspaceReducer(created, { type: "clusterUndo" });
    expect(undone.clusters).toEqual(ws.clusters);
    expect(undone.version).toBe(1);
    expect(undone.history).toHaveLength(0);
  });
});

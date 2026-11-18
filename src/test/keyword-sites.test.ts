import { describe, expect, it } from "vitest";
import { DEMO_SITES, DEMO_SITE_DASHBOARDS } from "@/mocks/keywordSites";
import { getSiteDashboard, pickActiveSiteId } from "@/features/keywords/siteState";

describe("keyword sites", () => {
  it("every demo site has a distinct siteId and a tenantId", () => {
    expect(new Set(DEMO_SITES.map((s) => s.siteId)).size).toBe(DEMO_SITES.length);
    for (const s of DEMO_SITES) expect(s.tenantId).toBeTruthy();
  });
  it("dashboard data only contains records of the selected site", () => {
    const d = getSiteDashboard(DEMO_SITE_DASHBOARDS, "site-blog")!;
    expect(d.siteId).toBe("site-blog");
    for (const r of [...d.activity, ...d.opportunities]) expect(r.siteId).toBe("site-blog");
    expect(d.kpis.keywords).not.toBe(
      getSiteDashboard(DEMO_SITE_DASHBOARDS, "site-shop")!.kpis.keywords,
    );
  });
  it("a site without demo data returns null (empty state)", () => {
    expect(getSiteDashboard(DEMO_SITE_DASHBOARDS, "site-new")).toBeNull();
  });
  it("deactivating the selected site falls back to the first active site", () => {
    const sites = DEMO_SITES.map((s) =>
      s.siteId === "site-shop" ? { ...s, status: "inactive" as const } : s,
    );
    expect(pickActiveSiteId(sites, "site-shop")).toBe("site-blog");
  });
  it("no active sites means no selection", () => {
    expect(
      pickActiveSiteId(
        DEMO_SITES.map((s) => ({ ...s, status: "inactive" as const })),
        "site-shop",
      ),
    ).toBeNull();
  });
});

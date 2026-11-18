import { QueryClient } from "@tanstack/react-query";
import { createRouter, rootRouteId } from "@tanstack/react-router";
import { describe, expect, it } from "vitest";
import { routeTree } from "@/routeTree.gen";
import { NAV_ITEMS } from "@/config/navigation";
import { EXTERNAL_SERVICES } from "@/mocks/services";

describe("navigation", () => {
  it("has the 10 required sections", () => {
    expect(NAV_ITEMS).toHaveLength(10);
  });
  it.each(NAV_ITEMS.map((i) => i.to))("route %s exists", (to) => {
    const router = createRouter({ routeTree, context: { queryClient: new QueryClient() } });
    expect(router.matchRoutes(to).at(-1)?.routeId).not.toBe(rootRouteId);
  });
  it("never marks an external service as connected", () => {
    for (const s of EXTERNAL_SERVICES) expect(["not_connected", "planned"]).toContain(s.status);
  });
});

import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it, vi, afterEach } from "vitest";
import { AiProvidersPanel } from "@/features/ai-providers/AiProvidersPage";
import { icpeClient } from "@/lib/api/icpeClient";

describe("AI Providers & Models management UI", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders demo preview safely when FastAPI is offline without claiming live connection", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new Error("offline");
      }),
    );
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const container = document.createElement("div");
    document.body.appendChild(container);
    const root = createRoot(container);

    await act(async () => {
      root.render(
        <QueryClientProvider client={qc}>
          <AiProvidersPanel />
        </QueryClientProvider>,
      );
      await new Promise((r) => setTimeout(r, 20));
    });

    expect(container.textContent).toContain("پیش‌نمایش نمایشی");
    expect(container.textContent).toContain("TypeSafe Jev");
    expect(container.textContent).toContain("9Router Gateway");

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("fetches AI providers and task profiles cleanly via icpeClient", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/ai/providers")) {
        return new Response(
          JSON.stringify([
            {
              id: "aip_1",
              tenant_id: "tenant-demo-001",
              vendor: "jev",
              name: "TypeSafe Jev",
              adapter_type: "jev",
              base_url: "https://api.typesafe.ai/v1",
              is_enabled: true,
              health_status: "healthy",
              failure_count: 0,
              has_credentials: true,
              last_checked_at: null,
              last_error: null,
              capabilities: ["classification", "decision_making", "scoring_ranking"],
              models: [],
            },
          ]),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("[]", { status: 200, headers: { "Content-Type": "application/json" } });
    });
    vi.stubGlobal("fetch", fetchMock);

    const providers = await icpeClient.listAiProviders();
    expect(providers).toHaveLength(1);
    expect(providers[0]!.vendor).toBe("jev");
    expect(providers[0]!.has_credentials).toBe(true);
    expect(providers[0]!.capabilities).toContain("decision_making");
  });
});

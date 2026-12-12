import { act } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { describe, expect, it, vi, afterEach } from "vitest";
import { AiProvidersPanel } from "@/features/ai-providers/AiProvidersPage";
import * as hydratedModule from "@/hooks/use-hydrated";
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

  it("discovers 9Router models, registers DeepSeek, and tests registered model in live UI", async () => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    let registeredDeepSeek = false;
    vi.spyOn(icpeClient, "health").mockResolvedValue({
      status: "ok",
      database: "ok",
      redis: "ok",
      nine_router_configured: true,
    });
    vi.spyOn(icpeClient, "listAiTaskProfiles").mockResolvedValue([]);
    vi.spyOn(icpeClient, "getAiUsage").mockResolvedValue({
      days: 30,
      total_requests: 0,
      total_input_tokens: 0,
      total_output_tokens: 0,
      measured_cost_usd: 0,
      estimated_cost_usd: 0,
      by_provider: [],
    });
    vi.spyOn(icpeClient, "listAiLogs").mockResolvedValue([]);
    vi.spyOn(icpeClient, "listAiAuditLogs").mockResolvedValue([]);
    vi.spyOn(icpeClient, "listAiProviders").mockImplementation(async () => [
      {
        id: "aip_9r",
        tenant_id: "tenant-prod-1",
        vendor: "9router",
        name: "9Router Gateway",
        adapter_type: "9router",
        base_url: "https://router.bynara.id/v1",
        is_enabled: true,
        health_status: "healthy",
        failure_count: 0,
        has_credentials: true,
        last_checked_at: null,
        last_error: null,
        capabilities: ["text_generation", "reasoning"],
        models: [
          {
            id: "aim_existing",
            provider_id: "aip_9r",
            model_key: "Claude-GPT",
            display_name: "Claude-GPT",
            capabilities: ["text_generation"],
            context_window: null,
            input_cost_per_1m: null,
            output_cost_per_1m: null,
            avg_latency_ms: 120,
            quality_tier: 4,
            is_enabled: true,
          },
          ...(registeredDeepSeek
            ? [
                {
                  id: "aim_deepseek",
                  provider_id: "aip_9r",
                  model_key: "deepseek-chat",
                  display_name: "DeepSeek Chat",
                  capabilities: ["text_generation"],
                  context_window: null,
                  input_cost_per_1m: null,
                  output_cost_per_1m: null,
                  avg_latency_ms: null,
                  quality_tier: 3,
                  is_enabled: true,
                },
              ]
            : []),
        ],
      },
    ]);
    const discoverSpy = vi.spyOn(icpeClient, "discoverAiProviderModels").mockResolvedValue({
      ok: true,
      status: "ok",
      message: "Discovered 2 model(s) from 9router",
      latency_ms: 42,
      models: [
        { id: "Claude-GPT", owned_by: "9router", already_registered: true },
        { id: "deepseek-chat", owned_by: "deepseek", already_registered: false },
      ],
    });
    const registerSpy = vi.spyOn(icpeClient, "registerAiModel").mockImplementation(async (body) => {
      registeredDeepSeek = true;
      return {
        id: "aim_deepseek",
        provider_id: body.provider_id,
        model_key: body.model_key,
        display_name: body.display_name,
        capabilities: body.capabilities,
        context_window: null,
        input_cost_per_1m: null,
        output_cost_per_1m: null,
        avg_latency_ms: null,
        quality_tier: body.quality_tier ?? 3,
        is_enabled: true,
      };
    });
    const testModelSpy = vi.spyOn(icpeClient, "testAiModel").mockResolvedValue({
      ok: true,
      status: "healthy",
      message: "Model 'deepseek-chat' responded cleanly",
      latency_ms: 88,
    });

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
    });

    await vi.waitFor(() => {
      expect(container.textContent).toContain("Claude-GPT");
    });

    const discoverBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("کشف مدل‌ها"),
    );
    expect(discoverBtn).toBeTruthy();

    await act(async () => {
      discoverBtn!.click();
    });

    await vi.waitFor(() => {
      expect(discoverSpy).toHaveBeenCalledWith("aip_9r");
      expect(document.body.textContent).toContain("deepseek-chat");
    });

    const selectBtn = Array.from(document.body.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "انتخاب",
    );
    expect(selectBtn).toBeTruthy();

    await act(async () => {
      selectBtn!.click();
    });

    const submitBtn = Array.from(document.body.querySelectorAll("button")).find(
      (b) => b.getAttribute("type") === "submit" && b.textContent?.includes("ثبت مدل"),
    );
    expect(submitBtn).toBeTruthy();

    await act(async () => {
      submitBtn!.click();
    });

    await vi.waitFor(() => {
      expect(registerSpy).toHaveBeenCalledWith(
        expect.objectContaining({
          provider_id: "aip_9r",
          model_key: "deepseek-chat",
        }),
      );
      expect(document.body.textContent).toContain("مدل «deepseek-chat» با موفقیت ثبت شد.");
      expect(container.textContent).toContain("deepseek-chat");
    });

    const testModelBtns = Array.from(container.querySelectorAll("button")).filter((b) =>
      b.textContent?.includes("تست مدل"),
    );
    expect(testModelBtns.length).toBeGreaterThanOrEqual(2);

    await act(async () => {
      testModelBtns[1]!.click();
    });

    await vi.waitFor(() => {
      expect(testModelSpy).toHaveBeenCalledWith("aim_deepseek");
      expect(container.textContent).toContain("deepseek-chat: healthy (88ms)");
    });

    await act(async () => {
      root.unmount();
    });
    container.remove();
  });

  it("calls assignDefaultAiModel and testAiTaskRouting cleanly via icpeClient", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/ai/task-profiles/default-model")) {
        return new Response(
          JSON.stringify({
            provider_id: "aip_9r",
            model_id: "aim_ds",
            model_key: "deepseek-chat",
            updated_profile_keys: ["content_generation"],
            skipped_profile_keys: ["web_search"],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.endsWith("/ai/task-profiles/tp_1/test-routing")) {
        return new Response(
          JSON.stringify({
            ok: true,
            status: "healthy",
            message: "Model 'deepseek-chat' responded cleanly",
            latency_ms: 65,
            task_key: "content_generation",
            required_capability: "text_generation",
            resolved_provider_id: "aip_9r",
            resolved_provider_name: "9Router Gateway",
            resolved_model_id: "aim_ds",
            resolved_model_key: "deepseek-chat",
            used_fallback: false,
            candidates: [],
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response("{}", { status: 200, headers: { "Content-Type": "application/json" } });
    });
    vi.stubGlobal("fetch", fetchMock);

    const assigned = await icpeClient.assignDefaultAiModel({
      provider_id: "aip_9r",
      model_id: "aim_ds",
    });
    expect(assigned.model_key).toBe("deepseek-chat");
    expect(assigned.updated_profile_keys).toEqual(["content_generation"]);

    const routed = await icpeClient.testAiTaskRouting("tp_1");
    expect(routed.ok).toBe(true);
    expect(routed.resolved_model_key).toBe("deepseek-chat");
    expect(routed.used_fallback).toBe(false);
  });

  it("updates model pricing and enabled status via icpeClient.updateAiModel", async () => {
    const fetchMock = vi.fn(async () => {
      return new Response(
        JSON.stringify({
          id: "aim_ds",
          provider_id: "aip_9r",
          model_key: "deepseek-chat",
          display_name: "DeepSeek V3",
          capabilities: ["text_generation"],
          context_window: 128000,
          input_cost_per_1m: 0.27,
          output_cost_per_1m: 1.1,
          avg_latency_ms: null,
          quality_tier: 5,
          is_enabled: false,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const updated = await icpeClient.updateAiModel("aim_ds", {
      display_name: "DeepSeek V3",
      input_cost_per_1m: 0.27,
      output_cost_per_1m: 1.1,
      context_window: 128000,
      quality_tier: 5,
      is_enabled: false,
    });
    expect(updated.display_name).toBe("DeepSeek V3");
    expect(updated.input_cost_per_1m).toBe(0.27);
    expect(updated.is_enabled).toBe(false);
  });
});

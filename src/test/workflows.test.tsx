import { act, type ReactNode } from "react";
import { createRoot } from "react-dom/client";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { AuthContext } from "@/features/auth/AuthContext";
import type { AuthContextValue } from "@/features/auth/authTypes";
import * as demoPolicyModule from "@/features/auth/demoPolicy";
import {
  loadPendingWorkflowApprovals,
  mapWithConcurrency,
} from "@/features/workflows/workflowInboxLoader";
import {
  canCancelRun,
  canPauseRun,
  canRecoverRun,
  canResumeRun,
  hasRequiredApprovalRole,
  redactSensitiveValue,
  sanitizeEventDetails,
} from "@/features/workflows/workflowLabels";
import { WorkflowEventTimeline } from "@/features/workflows/WorkflowEventTimeline";
import { WorkflowsPage } from "@/features/workflows/WorkflowsPage";
import * as hydratedModule from "@/hooks/use-hydrated";
import { IcpeApiError, icpeClient } from "@/lib/api/icpeClient";
import type {
  WorkflowApprovalRequestDto,
  WorkflowDefinitionDto,
  WorkflowEventDto,
  WorkflowRunDto,
} from "@/types/workflows";

function makeAuthValue(
  role: "owner" | "admin" | "editor" | "viewer" = "editor",
  overrides: Partial<AuthContextValue> = {},
): AuthContextValue {
  return {
    status: "authenticated",
    user: {
      id: "user-1",
      email: "user@example.com",
      display_name: "کاربر آزمایشی",
      status: "active",
      must_change_password: false,
      is_platform_admin: false,
      last_login_at: null,
    },
    activeTenant: {
      id: "ten-1",
      name: "فضای کاری آزمایشی",
      role,
      status: "active",
      is_default: true,
    },
    memberships: [],
    mustChangePassword: false,
    webLocksSupported: true,
    login: vi.fn(),
    logout: vi.fn(),
    logoutAll: vi.fn(),
    switchTenant: vi.fn(),
    changePassword: vi.fn(),
    retryBootstrap: vi.fn(),
    ...overrides,
  };
}

const SAMPLE_DEFINITION: WorkflowDefinitionDto = {
  id: "def-1",
  tenant_id: "ten-1",
  template_key: "content_v1_keyword_to_wp_draft",
  name: "گردش‌کار تولید محتوا V1",
  current_version: 1,
  enabled: true,
  created_at: "2026-12-08T08:00:00Z",
  updated_at: "2026-12-08T08:00:00Z",
};

const SAMPLE_APPROVAL: WorkflowApprovalRequestDto = {
  id: "appr-1",
  tenant_id: "ten-1",
  run_id: "run-1",
  step_key: "wp_draft_gate",
  target_type: "wp_draft_gate",
  target_id: "proj-1",
  required_role: "editor",
  status: "pending",
  version: 2,
  requested_at: "2026-12-09T06:00:00Z",
  expires_at: "2099-12-12T06:00:00Z",
  decided_by: null,
  decided_at: null,
  decision_reason: null,
};

const SAMPLE_RUN: WorkflowRunDto = {
  id: "run-1",
  tenant_id: "ten-1",
  definition_version_id: "def-ver-1",
  project_id: "proj-1",
  site_id: "site-1",
  status: "waiting_approval",
  current_step_key: "wp_draft_gate",
  version: 5,
  attempt_count: 1,
  error_code: null,
  error_message: null,
  started_at: "2026-12-09T06:00:00Z",
  finished_at: null,
  created_at: "2026-12-09T05:59:00Z",
  updated_at: "2026-12-09T06:05:00Z",
  steps: [
    {
      id: "step-1",
      tenant_id: "ten-1",
      run_id: "run-1",
      step_key: "brief",
      attempt: 1,
      status: "completed",
      domain_job_id: null,
      error_code: null,
      started_at: "2026-12-09T06:00:00Z",
      finished_at: "2026-12-09T06:02:00Z",
      created_at: "2026-12-09T06:00:00Z",
      updated_at: "2026-12-09T06:02:00Z",
    },
    {
      id: "step-2",
      tenant_id: "ten-1",
      run_id: "run-1",
      step_key: "wp_draft_gate",
      attempt: 1,
      status: "waiting_approval",
      domain_job_id: null,
      error_code: null,
      started_at: "2026-12-09T06:04:00Z",
      finished_at: null,
      created_at: "2026-12-09T06:04:00Z",
      updated_at: "2026-12-09T06:05:00Z",
    },
  ],
  approvals: [SAMPLE_APPROVAL],
};

const SAMPLE_EVENTS: WorkflowEventDto[] = [
  {
    id: "evt-1",
    tenant_id: "ten-1",
    run_id: "run-1",
    step_key: "wp_draft_gate",
    event_type: "approval.requested",
    actor_type: "system",
    actor_id: null,
    details_json: { target_type: "wp_draft_gate", api_key: "should-be-redacted" },
    created_at: "2026-12-09T06:05:00Z",
  },
];

async function flushUi() {
  await act(async () => {
    await new Promise((r) => setTimeout(r, 0));
  });
}

function renderWithProviders(ui: ReactNode, authValue: AuthContextValue) {
  const container = document.createElement("div");
  document.body.appendChild(container);
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  const root = createRoot(container);
  act(() => {
    root.render(
      <QueryClientProvider client={queryClient}>
        <AuthContext.Provider value={authValue}>{ui}</AuthContext.Provider>
      </QueryClientProvider>,
    );
  });
  return {
    container,
    unmount: () => {
      act(() => root.unmount());
      container.remove();
    },
  };
}

describe("CP-07 Workflow helpers", () => {
  it("evaluates run control state guards accurately", () => {
    expect(canPauseRun("running")).toBe(true);
    expect(canPauseRun("waiting_approval")).toBe(true);
    expect(canPauseRun("paused")).toBe(false);
    expect(canPauseRun("completed")).toBe(false);

    expect(canResumeRun("paused")).toBe(true);
    expect(canResumeRun("running")).toBe(false);

    expect(canCancelRun("paused")).toBe(true);
    expect(canCancelRun("completed")).toBe(false);
    expect(canCancelRun("requires_attention")).toBe(false);

    expect(canRecoverRun("requires_attention")).toBe(true);
    expect(canRecoverRun("failed")).toBe(false);
  });

  it("checks approval role hierarchy and redacts sensitive event details", () => {
    expect(hasRequiredApprovalRole("owner", "owner")).toBe(true);
    expect(hasRequiredApprovalRole("admin", "owner")).toBe(false);
    expect(hasRequiredApprovalRole("admin", "admin")).toBe(true);
    expect(hasRequiredApprovalRole("editor", "editor")).toBe(true);
    expect(hasRequiredApprovalRole("viewer", "editor")).toBe(false);

    const sanitized = sanitizeEventDetails({
      target_type: "article",
      api_key: "secret-123",
      access_token: "tok",
      attempt: 2,
    });
    expect(sanitized).toEqual([
      ["target_type", "article"],
      ["api_key", "[REDACTED]"],
      ["access_token", "[REDACTED]"],
      ["attempt", "2"],
    ]);
  });

  it("recursively redacts nested objects, arrays, and handles circular/unexpected values", () => {
    const circular: Record<string, unknown> = { safe: "ok", api_key: "top-secret" };
    circular["self"] = circular;

    const redacted = redactSensitiveValue({
      nested: {
        access_token: "raw-access-token",
        credentials: {
          password: "raw-password",
          authorization: "Bearer raw-jwt",
        },
        okField: "visible",
      },
      items: [
        { api_key: "arr-secret", step: "brief" },
        [{ client_secret: "deep-secret", count: 3 }],
        null,
        undefined,
      ],
      fn: () => "ignored",
      circular,
    }) as Record<string, unknown>;

    const serialized = JSON.stringify(redacted);
    expect(serialized).not.toContain("raw-access-token");
    expect(serialized).not.toContain("raw-password");
    expect(serialized).not.toContain("Bearer raw-jwt");
    expect(serialized).not.toContain("arr-secret");
    expect(serialized).not.toContain("deep-secret");
    expect(serialized).not.toContain("top-secret");
    expect(serialized).toContain("visible");
    expect(serialized).toContain("brief");
    expect(serialized).toContain("[Circular]");
    expect(serialized).toContain("[Unsupported]");

    const timelineEntries = sanitizeEventDetails({
      payload: {
        auth: { access_token: "nested-tok", password: "nested-pw" },
        headers: [{ authorization: "Bearer xyz", "x-ok": "1" }],
      },
    });
    expect(timelineEntries).toHaveLength(1);
    expect(timelineEntries[0]?.[0]).toBe("payload");
    expect(timelineEntries[0]?.[1]).not.toContain("nested-tok");
    expect(timelineEntries[0]?.[1]).not.toContain("nested-pw");
    expect(timelineEntries[0]?.[1]).not.toContain("Bearer xyz");
    expect(timelineEntries[0]?.[1]).toContain("[REDACTED]");
    expect(timelineEntries[0]?.[1]).toContain("x-ok");
  });

  it("redacts hyphenated and underscored sensitive keys at top-level, nested objects, and arrays", () => {
    const input = {
      "x-api-key": "raw-x-api-key",
      "api-key": "raw-api-key",
      "private-key": "raw-private-key-hyphen",
      private_key: "raw-private-key-under",
      access_token: "raw-access-token",
      "client-secret": "raw-client-secret",
      authorization: "Bearer raw-auth",
      safe_top: "visible-top",
      nested: {
        "x-api-key": "nested-x-api-key",
        "client-secret": "nested-client-secret",
        "private-key": "nested-private-key",
        safeNested: "visible-nested",
      },
      arr: [
        { "api-key": "arr-api-key", label: "visible-item-1" },
        { private_key: "arr-private-key", access_token: "arr-token", label: "visible-item-2" },
      ],
    };

    const redacted = redactSensitiveValue(input) as Record<string, unknown>;
    const serialized = JSON.stringify(redacted);

    expect(redacted["x-api-key"]).toBe("[REDACTED]");
    expect(redacted["api-key"]).toBe("[REDACTED]");
    expect(redacted["private-key"]).toBe("[REDACTED]");
    expect(redacted["private_key"]).toBe("[REDACTED]");
    expect(redacted["access_token"]).toBe("[REDACTED]");
    expect(redacted["client-secret"]).toBe("[REDACTED]");
    expect(redacted["authorization"]).toBe("[REDACTED]");
    expect(redacted["safe_top"]).toBe("visible-top");

    for (const raw of [
      "raw-x-api-key",
      "raw-api-key",
      "raw-private-key-hyphen",
      "raw-private-key-under",
      "raw-access-token",
      "raw-client-secret",
      "Bearer raw-auth",
      "nested-x-api-key",
      "nested-client-secret",
      "nested-private-key",
      "arr-api-key",
      "arr-private-key",
      "arr-token",
    ]) {
      expect(serialized).not.toContain(raw);
    }

    expect(serialized).toContain("visible-top");
    expect(serialized).toContain("visible-nested");
    expect(serialized).toContain("visible-item-1");
    expect(serialized).toContain("visible-item-2");

    const sanitizedEntries = sanitizeEventDetails(input);
    const entryMap = Object.fromEntries(sanitizedEntries);
    expect(entryMap["x-api-key"]).toBe("[REDACTED]");
    expect(entryMap["api-key"]).toBe("[REDACTED]");
    expect(entryMap["private-key"]).toBe("[REDACTED]");
    expect(entryMap["client-secret"]).toBe("[REDACTED]");
    expect(entryMap["safe_top"]).toBe("visible-top");
    expect(entryMap["nested"]).not.toContain("nested-x-api-key");
    expect(entryMap["nested"]).toContain("visible-nested");
    expect(entryMap["arr"]).not.toContain("arr-api-key");
    expect(entryMap["arr"]).toContain("visible-item-1");
  });

  it("paginates waiting_approval runs beyond first page and bounds detail hydration concurrency", async () => {
    const allRuns: WorkflowRunDto[] = Array.from({ length: 7 }, (_, i) => ({
      ...SAMPLE_RUN,
      id: `run-page-${i + 1}`,
      approvals: [
        {
          ...SAMPLE_APPROVAL,
          id: `appr-page-${i + 1}`,
          run_id: `run-page-${i + 1}`,
        },
      ],
    }));

    let inFlight = 0;
    let maxInFlight = 0;

    const listSpy = vi.fn(
      async (params?: { offset?: number | undefined; limit?: number | undefined }) => {
        const offset = params?.offset ?? 0;
        const limit = params?.limit ?? 50;
        return allRuns.slice(offset, offset + limit);
      },
    );

    const getRunSpy = vi.fn(async (runId: string) => {
      inFlight += 1;
      maxInFlight = Math.max(maxInFlight, inFlight);
      await new Promise((r) => setTimeout(r, 5));
      inFlight -= 1;
      return allRuns.find((r) => r.id === runId)!;
    });

    const approvals = await loadPendingWorkflowApprovals(
      { listWorkflowRuns: listSpy, getWorkflowRun: getRunSpy },
      { pageSize: 3, concurrency: 2 },
    );

    expect(listSpy).toHaveBeenCalledTimes(3);
    expect(listSpy).toHaveBeenNthCalledWith(1, {
      status: "waiting_approval",
      limit: 3,
      offset: 0,
    });
    expect(listSpy).toHaveBeenNthCalledWith(2, {
      status: "waiting_approval",
      limit: 3,
      offset: 3,
    });
    expect(listSpy).toHaveBeenNthCalledWith(3, {
      status: "waiting_approval",
      limit: 3,
      offset: 6,
    });
    expect(getRunSpy).toHaveBeenCalledTimes(7);
    expect(maxInFlight).toBeLessThanOrEqual(2);
    expect(approvals.map((a) => a.id)).toEqual([
      "appr-page-1",
      "appr-page-2",
      "appr-page-3",
      "appr-page-4",
      "appr-page-5",
      "appr-page-6",
      "appr-page-7",
    ]);

    const ordered = await mapWithConcurrency([1, 2, 3, 4], 2, async (n) => n * 10);
    expect(ordered).toEqual([10, 20, 30, 40]);
  });

  it("never renders nested sensitive values in WorkflowEventTimeline", () => {
    const events: WorkflowEventDto[] = [
      {
        id: "evt-nested",
        tenant_id: "ten-1",
        run_id: "run-1",
        step_key: "article",
        event_type: "step.failed",
        actor_type: "system",
        actor_id: null,
        details_json: {
          context: {
            access_token: "secret-nested-tok",
            password: "secret-nested-pw",
            api_key: "secret-nested-key",
            authorization: "Bearer secret-nested-auth",
          },
          steps: [{ secret: "secret-in-array", name: "safe-step" }],
        },
        created_at: "2026-12-09T06:05:00Z",
      },
    ];

    const { container, unmount } = renderWithProviders(
      <WorkflowEventTimeline events={events} isLoading={false} errorMessage={null} />,
      makeAuthValue("editor"),
    );

    expect(container.textContent).toContain("[REDACTED]");
    expect(container.textContent).toContain("safe-step");
    expect(container.textContent).not.toContain("secret-nested-tok");
    expect(container.textContent).not.toContain("secret-nested-pw");
    expect(container.textContent).not.toContain("secret-nested-key");
    expect(container.textContent).not.toContain("secret-nested-auth");
    expect(container.textContent).not.toContain("secret-in-array");
    unmount();
  });
});

describe("CP-07 icpeClient workflow methods", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("calls workflow endpoints with expected paths, query params, and bodies", async () => {
    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockResolvedValueOnce(
        new Response(JSON.stringify([SAMPLE_RUN]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      )
      .mockResolvedValueOnce(
        new Response(JSON.stringify(SAMPLE_APPROVAL), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
      );

    const runs = await icpeClient.listWorkflowRuns({
      status: "waiting_approval",
      limit: 20,
      offset: 0,
    });
    expect(runs).toHaveLength(1);
    expect(fetchMock.mock.calls[0]?.[0]).toContain(
      "/workflow-runs?status=waiting_approval&limit=20&offset=0",
    );

    await icpeClient.decideWorkflowApproval("appr-1", {
      decision: "approved",
      expected_version: 2,
      reason: "تایید شد",
    });
    expect(fetchMock.mock.calls[1]?.[0]).toContain("/workflow-approvals/appr-1/decision");
    expect(fetchMock.mock.calls[1]?.[1]?.method).toBe("POST");
    expect(fetchMock.mock.calls[1]?.[1]?.body).toBe(
      JSON.stringify({
        decision: "approved",
        expected_version: 2,
        reason: "تایید شد",
      }),
    );
  });
});

describe("CP-07 WorkflowsPage UI", () => {
  beforeEach(() => {
    vi.spyOn(hydratedModule, "useHydrated").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(false);
    vi.spyOn(demoPolicyModule, "shouldUseDemoMode").mockReturnValue(false);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("renders disabled state cleanly when backend returns 404 (CP07_WORKFLOWS_ENABLED=false)", async () => {
    vi.spyOn(icpeClient, "listSites").mockResolvedValue([]);
    vi.spyOn(icpeClient, "listWorkflowDefinitions").mockRejectedValue(
      new IcpeApiError(404, "CP-07 workflows are disabled."),
    );
    vi.spyOn(icpeClient, "listWorkflowRuns").mockRejectedValue(
      new IcpeApiError(404, "CP-07 workflows are disabled."),
    );

    const { container, unmount } = renderWithProviders(<WorkflowsPage />, makeAuthValue("editor"));
    await flushUi();
    await flushUi();

    expect(container.textContent).toContain("ماژول گردش‌کارهای چندمرحله‌ای غیرفعال است");
    expect(container.textContent).not.toContain("wf-run-demo-1");
    unmount();
  });

  it("renders live definitions, runs, run detail timeline, and executes pause with expected_version", async () => {
    vi.spyOn(icpeClient, "listSites").mockResolvedValue([]);
    vi.spyOn(icpeClient, "listWorkflowDefinitions").mockResolvedValue([SAMPLE_DEFINITION]);
    vi.spyOn(icpeClient, "listWorkflowRuns").mockResolvedValue([SAMPLE_RUN]);
    vi.spyOn(icpeClient, "getWorkflowRun").mockResolvedValue(SAMPLE_RUN);
    vi.spyOn(icpeClient, "listWorkflowRunEvents").mockResolvedValue(SAMPLE_EVENTS);
    const pauseSpy = vi
      .spyOn(icpeClient, "pauseWorkflowRun")
      .mockResolvedValue({ ...SAMPLE_RUN, status: "paused", version: 6 });

    const { container, unmount } = renderWithProviders(<WorkflowsPage />, makeAuthValue("editor"));
    await flushUi();
    await flushUi();

    expect(container.textContent).toContain("گردش‌کار تولید محتوا V1");
    expect(container.textContent).toContain("run-1");

    const viewBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("مشاهده"),
    );
    expect(viewBtn).toBeDefined();
    await act(async () => {
      viewBtn!.click();
    });
    await flushUi();

    expect(container.textContent).toContain("خط زمانی مراحل اجرا");
    expect(container.textContent).toContain("[REDACTED]");
    expect(container.textContent).not.toContain("should-be-redacted");

    const pauseBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("توقف موقت"),
    );
    expect(pauseBtn).toBeDefined();
    await act(async () => {
      pauseBtn!.click();
    });
    await flushUi();

    const confirmBtn = Array.from(document.body.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تایید و اجرا"),
    );
    expect(confirmBtn).toBeDefined();
    await act(async () => {
      confirmBtn!.click();
    });
    await flushUi();

    expect(pauseSpy).toHaveBeenCalledWith("run-1", {
      expected_version: 5,
      reason: null,
    });
    unmount();
  });

  it("hides editor/admin control buttons for viewer role", async () => {
    vi.spyOn(icpeClient, "listSites").mockResolvedValue([]);
    vi.spyOn(icpeClient, "listWorkflowDefinitions").mockResolvedValue([SAMPLE_DEFINITION]);
    vi.spyOn(icpeClient, "listWorkflowRuns").mockResolvedValue([SAMPLE_RUN]);
    vi.spyOn(icpeClient, "getWorkflowRun").mockResolvedValue(SAMPLE_RUN);
    vi.spyOn(icpeClient, "listWorkflowRunEvents").mockResolvedValue(SAMPLE_EVENTS);

    const { container, unmount } = renderWithProviders(<WorkflowsPage />, makeAuthValue("viewer"));
    await flushUi();
    await flushUi();

    expect(container.textContent).not.toContain("شروع اجرا");

    const viewBtn = Array.from(container.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("مشاهده"),
    );
    await act(async () => {
      viewBtn!.click();
    });
    await flushUi();

    expect(container.textContent).not.toContain("توقف موقت");
    expect(container.textContent).not.toContain("لغو اجرا");
    unmount();
  });

  it("submits approval decision with expected_version and surfaces 409 approval_expired safely", async () => {
    vi.spyOn(icpeClient, "listSites").mockResolvedValue([]);
    vi.spyOn(icpeClient, "listWorkflowDefinitions").mockResolvedValue([SAMPLE_DEFINITION]);
    vi.spyOn(icpeClient, "listWorkflowRuns").mockResolvedValue([SAMPLE_RUN]);
    vi.spyOn(icpeClient, "getWorkflowRun").mockResolvedValue(SAMPLE_RUN);
    vi.spyOn(icpeClient, "listWorkflowRunEvents").mockResolvedValue(SAMPLE_EVENTS);
    const decideSpy = vi.spyOn(icpeClient, "decideWorkflowApproval").mockRejectedValue(
      new IcpeApiError(409, "Workflow approval request has expired.", {
        code: "approval_expired",
      }),
    );

    const { container, unmount } = renderWithProviders(<WorkflowsPage />, makeAuthValue("editor"));
    await flushUi();
    await flushUi();

    const approvalsTab = Array.from(container.querySelectorAll('[role="tab"]')).find((b) =>
      b.textContent?.includes("صندوق تاییدیه‌ها"),
    ) as HTMLElement | undefined;
    expect(approvalsTab).toBeDefined();
    await act(async () => {
      approvalsTab!.dispatchEvent(new MouseEvent("mousedown", { bubbles: true }));
      approvalsTab!.click();
    });
    await flushUi();

    const approveBtn = Array.from(container.querySelectorAll("button")).find(
      (b) => b.textContent?.trim() === "تایید",
    );
    expect(approveBtn).toBeDefined();
    await act(async () => {
      approveBtn!.click();
    });
    await flushUi();

    const confirmBtn = Array.from(document.body.querySelectorAll("button")).find((b) =>
      b.textContent?.includes("تایید نهایی"),
    );
    expect(confirmBtn).toBeDefined();
    await act(async () => {
      confirmBtn!.click();
    });
    await flushUi();

    expect(decideSpy).toHaveBeenCalledWith("appr-1", {
      decision: "approved",
      expected_version: 2,
      reason: null,
    });
    expect(document.body.textContent).toContain("این درخواست تایید منقضی شده است");
    unmount();
  });

  it("shows DemoBadge in demo mode and does not simulate mutations", async () => {
    vi.spyOn(demoPolicyModule, "isDemoModeAllowed").mockReturnValue(true);
    vi.spyOn(demoPolicyModule, "shouldUseDemoMode").mockReturnValue(true);

    const { container, unmount } = renderWithProviders(
      <WorkflowsPage />,
      makeAuthValue("editor", { status: "unauthenticated", activeTenant: null }),
    );
    await flushUi();

    expect(container.textContent).toContain("پیش‌نمایش نمایشی");
    expect(container.textContent).toContain("wf-run-demo-1");
    unmount();
  });
});

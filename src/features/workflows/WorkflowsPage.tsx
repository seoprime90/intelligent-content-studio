import { useContext, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertCircle,
  ChevronLeft,
  ChevronRight,
  Eye,
  Info,
  Play,
  RefreshCw,
  Workflow,
} from "lucide-react";
import { DemoBadge } from "@/components/common/DemoBadge";
import { EmptyState } from "@/components/common/EmptyState";
import { PageHeader } from "@/components/common/PageHeader";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Skeleton } from "@/components/ui/skeleton";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { AuthContext } from "@/features/auth/AuthContext";
import { isDemoModeAllowed, shouldUseDemoMode } from "@/features/auth/demoPolicy";
import { useHydrated } from "@/hooks/use-hydrated";
import { icpeClient } from "@/lib/api/icpeClient";
import { DEMO_SITES } from "@/mocks/keywordSites";
import {
  DEMO_WORKFLOW_DEFINITIONS,
  DEMO_WORKFLOW_EVENTS,
  DEMO_WORKFLOW_RUNS,
} from "@/mocks/workflows";
import type {
  WorkflowApprovalRequestDto,
  WorkflowDefinitionDto,
  WorkflowRecoverAction,
  WorkflowRunDto,
  WorkflowRunStartRequestDto,
  WorkflowRunStatus,
} from "@/types/workflows";
import { WorkflowApprovalDecisionDialog } from "./WorkflowApprovalDecisionDialog";
import { WorkflowApprovalInbox } from "./WorkflowApprovalInbox";
import {
  canUserEditWorkflows,
  formatStepLabel,
  formatWorkflowApiError,
  formatWorkflowDateTime,
  isWorkflowFeatureDisabledError,
  WORKFLOW_RUN_FILTER_STATUSES,
  WORKFLOW_RUN_STATUS_META,
} from "./workflowLabels";
import type { WorkflowControlAction } from "./WorkflowRunControls";
import { WorkflowRunDetailPanel } from "./WorkflowRunDetailPanel";
import { WorkflowStartDialog } from "./WorkflowStartDialog";

const PAGE_SIZE = 20;

export function WorkflowsPage() {
  const hydrated = useHydrated();
  const auth = useContext(AuthContext);
  const queryClient = useQueryClient();

  const useDemoMode = shouldUseDemoMode(auth?.status, isDemoModeAllowed());
  const isAuthReady = auth
    ? hydrated && auth.status === "authenticated" && !auth.mustChangePassword
    : false;
  const userRole = auth?.activeTenant?.role;
  const tenantKey = auth?.activeTenant?.id ?? "none";

  const [activeTab, setActiveTab] = useState<"dashboard" | "approvals">("dashboard");
  const [statusFilter, setStatusFilter] = useState<WorkflowRunStatus | "all">("all");
  const [siteFilter, setSiteFilter] = useState<string>("all");
  const [projectFilter, setProjectFilter] = useState<string>("");
  const [pageOffset, setPageOffset] = useState(0);

  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [startDefinition, setStartDefinition] = useState<WorkflowDefinitionDto | null>(null);
  const [startError, setStartError] = useState<string | null>(null);
  const [controlError, setControlError] = useState<string | null>(null);
  const [approvalDialogState, setApprovalDialogState] = useState<{
    approval: WorkflowApprovalRequestDto | null;
    decision: "approved" | "rejected" | null;
  }>({ approval: null, decision: null });
  const [approvalError, setApprovalError] = useState<string | null>(null);

  const sitesQuery = useQuery({
    queryKey: ["icpe", "sites", tenantKey],
    queryFn: () => icpeClient.listSites(),
    enabled: !useDemoMode && isAuthReady,
    staleTime: 30_000,
    refetchOnWindowFocus: false,
  });

  const siteOptions = useMemo(() => {
    if (useDemoMode) {
      return DEMO_SITES.map((s) => ({ id: s.siteId, label: s.name }));
    }
    return (sitesQuery.data ?? []).map((s) => ({ id: s.siteId, label: s.name }));
  }, [useDemoMode, sitesQuery.data]);

  const definitionsQuery = useQuery({
    queryKey: ["icpe", "workflows", "definitions", tenantKey],
    queryFn: () => icpeClient.listWorkflowDefinitions(),
    enabled: !useDemoMode && isAuthReady,
    staleTime: 30_000,
    retry: false,
    refetchOnWindowFocus: false,
  });

  const runFilters = useMemo(
    () => ({
      status: statusFilter === "all" ? undefined : statusFilter,
      site_id: siteFilter === "all" ? undefined : siteFilter,
      project_id: projectFilter.trim() || undefined,
      limit: PAGE_SIZE,
      offset: pageOffset,
    }),
    [statusFilter, siteFilter, projectFilter, pageOffset],
  );

  const runsQuery = useQuery({
    queryKey: ["icpe", "workflows", "runs", tenantKey, runFilters],
    queryFn: () => icpeClient.listWorkflowRuns(runFilters),
    enabled: !useDemoMode && isAuthReady,
    staleTime: 10_000,
    retry: false,
    refetchOnWindowFocus: false,
  });

  const featureDisabled =
    !useDemoMode &&
    isAuthReady &&
    (isWorkflowFeatureDisabledError(definitionsQuery.error) ||
      isWorkflowFeatureDisabledError(runsQuery.error));

  const approvalInboxQuery = useQuery({
    queryKey: ["icpe", "workflows", "approval-inbox", tenantKey],
    queryFn: async (): Promise<WorkflowApprovalRequestDto[]> => {
      const waitingRuns = await icpeClient.listWorkflowRuns({
        status: "waiting_approval",
        limit: 50,
        offset: 0,
      });
      if (waitingRuns.length === 0) return [];
      const details = await Promise.all(
        waitingRuns.map((run) => icpeClient.getWorkflowRun(run.id)),
      );
      const pending: WorkflowApprovalRequestDto[] = [];
      for (const detail of details) {
        for (const appr of detail.approvals ?? []) {
          if (appr.status === "pending") {
            pending.push(appr);
          }
        }
      }
      return pending;
    },
    enabled: !useDemoMode && isAuthReady && !featureDisabled,
    staleTime: 10_000,
    retry: false,
    refetchOnWindowFocus: false,
  });

  const runDetailQuery = useQuery({
    queryKey: ["icpe", "workflows", "run-detail", tenantKey, selectedRunId],
    queryFn: () => icpeClient.getWorkflowRun(selectedRunId!),
    enabled: !useDemoMode && isAuthReady && Boolean(selectedRunId) && !featureDisabled,
    staleTime: 5_000,
    retry: false,
    refetchOnWindowFocus: false,
  });

  const runEventsQuery = useQuery({
    queryKey: ["icpe", "workflows", "run-events", tenantKey, selectedRunId],
    queryFn: () => icpeClient.listWorkflowRunEvents(selectedRunId!, { limit: 100, offset: 0 }),
    enabled: !useDemoMode && isAuthReady && Boolean(selectedRunId) && !featureDisabled,
    staleTime: 5_000,
    retry: false,
    refetchOnWindowFocus: false,
  });

  async function invalidateWorkflowQueries() {
    await queryClient.invalidateQueries({ queryKey: ["icpe", "workflows"] });
  }

  const startRunMutation = useMutation({
    mutationFn: (body: WorkflowRunStartRequestDto) => icpeClient.startWorkflowRun(body),
    onSuccess: async (created) => {
      setStartError(null);
      setStartDefinition(null);
      await invalidateWorkflowQueries();
      setSelectedRunId(created.id);
    },
    onError: (err) => {
      setStartError(formatWorkflowApiError(err, "خطا در شروع اجرای گردش‌کار"));
    },
  });

  const controlMutation = useMutation({
    mutationFn: async (payload: {
      runId: string;
      action: WorkflowControlAction;
      expectedVersion: number;
      reason: string | null;
      recoverAction?: WorkflowRecoverAction | undefined;
    }) => {
      if (payload.action === "pause") {
        return icpeClient.pauseWorkflowRun(payload.runId, {
          expected_version: payload.expectedVersion,
          reason: payload.reason,
        });
      }
      if (payload.action === "resume") {
        return icpeClient.resumeWorkflowRun(payload.runId, {
          expected_version: payload.expectedVersion,
          reason: payload.reason,
        });
      }
      if (payload.action === "cancel") {
        return icpeClient.cancelWorkflowRun(payload.runId, {
          expected_version: payload.expectedVersion,
          reason: payload.reason,
        });
      }
      return icpeClient.recoverWorkflowRun(payload.runId, {
        action: payload.recoverAction ?? "reopen_approval",
        expected_version: payload.expectedVersion,
        reason: payload.reason,
      });
    },
    onSuccess: async () => {
      setControlError(null);
      await invalidateWorkflowQueries();
    },
    onError: async (err) => {
      setControlError(formatWorkflowApiError(err, "خطا در اجرای عملیات کنترل گردش‌کار"));
      await invalidateWorkflowQueries();
    },
  });

  const approvalDecisionMutation = useMutation({
    mutationFn: (payload: {
      approvalId: string;
      decision: "approved" | "rejected";
      expectedVersion: number;
      reason: string | null;
    }) =>
      icpeClient.decideWorkflowApproval(payload.approvalId, {
        decision: payload.decision,
        expected_version: payload.expectedVersion,
        reason: payload.reason,
      }),
    onSuccess: async () => {
      setApprovalError(null);
      setApprovalDialogState({ approval: null, decision: null });
      await invalidateWorkflowQueries();
    },
    onError: async (err) => {
      setApprovalError(formatWorkflowApiError(err, "خطا در ثبت تصمیم تاییدیه"));
      await invalidateWorkflowQueries();
    },
  });

  const definitions = useDemoMode ? DEMO_WORKFLOW_DEFINITIONS : (definitionsQuery.data ?? []);

  const runs = useMemo(() => {
    if (!useDemoMode) {
      return runsQuery.data ?? [];
    }
    return DEMO_WORKFLOW_RUNS.filter((r) => {
      if (statusFilter !== "all" && r.status !== statusFilter) return false;
      if (siteFilter !== "all" && r.site_id !== siteFilter) return false;
      if (projectFilter.trim() && !r.project_id.includes(projectFilter.trim())) return false;
      return true;
    });
  }, [useDemoMode, runsQuery.data, statusFilter, siteFilter, projectFilter]);

  const inboxApprovals = useMemo(() => {
    if (!useDemoMode) {
      return approvalInboxQuery.data ?? [];
    }
    return DEMO_WORKFLOW_RUNS.flatMap((r) => r.approvals ?? []).filter(
      (a) => a.status === "pending",
    );
  }, [useDemoMode, approvalInboxQuery.data]);

  const selectedRun: WorkflowRunDto | null = useMemo(() => {
    if (!selectedRunId) return null;
    if (useDemoMode) {
      return DEMO_WORKFLOW_RUNS.find((r) => r.id === selectedRunId) ?? null;
    }
    return runDetailQuery.data ?? null;
  }, [selectedRunId, useDemoMode, runDetailQuery.data]);

  const selectedRunEvents = useMemo(() => {
    if (!selectedRunId) return [];
    if (useDemoMode) {
      return DEMO_WORKFLOW_EVENTS.filter((e) => e.run_id === selectedRunId);
    }
    return runEventsQuery.data ?? [];
  }, [selectedRunId, useDemoMode, runEventsQuery.data]);

  const hasNextPage = !useDemoMode && runs.length === PAGE_SIZE;
  const hasPrevPage = !useDemoMode && pageOffset > 0;
  const canStartRun = !useDemoMode && !featureDisabled && canUserEditWorkflows(userRole);

  return (
    <>
      <PageHeader
        title="گردش‌کارها"
        description="مدیریت اجراهای چندمرحله‌ای تولید محتوا، صندوق تاییدیه‌ها، کنترل وضعیت و خط زمانی ممیزی."
        meta={
          useDemoMode ? (
            <DemoBadge />
          ) : featureDisabled ? (
            <StatusBadge tone="neutral">غیرفعال در سرور</StatusBadge>
          ) : isAuthReady ? (
            <StatusBadge tone="success">متصل به موتور گردش‌کار</StatusBadge>
          ) : undefined
        }
      />

      {useDemoMode && (
        <div
          role="note"
          className="mb-6 flex items-start gap-3 rounded-xl border border-demo/25 bg-demo-soft demo-stripes px-4 py-3 text-sm text-foreground"
        >
          <Info className="mt-0.5 size-4 shrink-0 text-demo" aria-hidden />
          <p className="leading-7">
            داده‌های این صفحه در حالت <strong>پیش‌نمایش نمایشی</strong> هستند. در این حالت عملیات
            تغییر وضعیت (شروع، توقف، تایید یا رد) شبیه‌سازی نمی‌شوند.
          </p>
        </div>
      )}

      {auth?.status === "loading" ? (
        <SectionCard title="در حال بررسی وضعیت نشست" description="لطفاً چند لحظه صبر کنید...">
          <p className="text-sm leading-7 text-muted-foreground">
            در حال بررسی وضعیت احراز هویت فضای کاری...
          </p>
        </SectionCard>
      ) : auth?.status === "service_unavailable" ? (
        <SectionCard
          title="سرویس احراز هویت در دسترس نیست"
          description="برقراری ارتباط با سرویس احراز هویت با خطا مواجه شد."
        >
          <p className="text-sm leading-7 text-destructive">
            سرویس احراز هویت در حال حاضر در دسترس نیست. لطفاً اتصال بک‌اند را بررسی کنید.
          </p>
        </SectionCard>
      ) : !useDemoMode && !isAuthReady ? (
        <SectionCard title="گردش‌کارهای فضای کاری" description="مشاهده اجراها و صندوق تاییدیه‌ها">
          <p className="text-sm leading-7 text-muted-foreground">
            برای دسترسی به گردش‌کارهای زنده، ابتدا وارد حساب کاربری خود شوید.
          </p>
        </SectionCard>
      ) : featureDisabled ? (
        <SectionCard
          title="ماژول گردش‌کارهای چندمرحله‌ای غیرفعال است"
          description="پیکربندی فعلی سرور اجازه دسترسی به مسیرهای CP-07 را نمی‌دهد."
        >
          <EmptyState
            icon={Workflow}
            title="گردش‌کارها فعال نشده‌اند"
            description="ویژگی CP-07 Workflows در این محیط غیرفعال است (CP07_WORKFLOWS_ENABLED=false). پس از فعال‌سازی توسط مدیر سیستم، تعریف‌ها و اجراهای گردش‌کار در اینجا نمایش داده می‌شوند."
          />
        </SectionCard>
      ) : selectedRunId ? (
        <WorkflowRunDetailPanel
          run={selectedRun}
          events={selectedRunEvents}
          isLoadingRun={!useDemoMode && runDetailQuery.isLoading}
          isLoadingEvents={!useDemoMode && runEventsQuery.isLoading}
          runError={
            !useDemoMode && runDetailQuery.error
              ? formatWorkflowApiError(runDetailQuery.error, "خطا در دریافت جزئیات اجرا")
              : null
          }
          eventsError={
            !useDemoMode && runEventsQuery.error
              ? formatWorkflowApiError(runEventsQuery.error, "خطا در دریافت رویدادهای اجرا")
              : null
          }
          controlError={controlError}
          isControlPending={controlMutation.isPending}
          userRole={userRole}
          isDemoMode={useDemoMode}
          onBack={() => {
            setSelectedRunId(null);
            setControlError(null);
          }}
          onRefresh={() => {
            void runDetailQuery.refetch();
            void runEventsQuery.refetch();
          }}
          onRetryEvents={() => {
            void runEventsQuery.refetch();
          }}
          onExecuteControl={async (payload) => {
            if (useDemoMode || !selectedRunId) return;
            await controlMutation.mutateAsync({
              runId: selectedRunId,
              ...payload,
            });
          }}
          onOpenApprovalDecision={(approval, decision) => {
            setApprovalError(null);
            setApprovalDialogState({ approval, decision });
          }}
        />
      ) : (
        <Tabs
          value={activeTab}
          onValueChange={(val) => setActiveTab(val === "approvals" ? "approvals" : "dashboard")}
          className="space-y-6"
        >
          <TabsList>
            <TabsTrigger value="dashboard">داشبورد گردش‌کارها</TabsTrigger>
            <TabsTrigger value="approvals">صندوق تاییدیه‌ها ({inboxApprovals.length})</TabsTrigger>
          </TabsList>

          <TabsContent value="dashboard" className="space-y-6">
            <SectionCard
              title="تعریف‌های گردش‌کار در دسترس"
              description="الگوهای نسخه‌دار فعال در فضای کاری"
              actions={
                !useDemoMode ? (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => void definitionsQuery.refetch()}
                    disabled={definitionsQuery.isFetching}
                  >
                    <RefreshCw className="size-3.5" aria-hidden />
                    به‌روزرسانی
                  </Button>
                ) : undefined
              }
            >
              {!useDemoMode && definitionsQuery.isLoading ? (
                <div className="space-y-2">
                  <Skeleton className="h-14 w-full rounded-lg" />
                </div>
              ) : !useDemoMode && definitionsQuery.error ? (
                <div
                  role="alert"
                  className="flex items-center justify-between gap-3 rounded-lg border border-destructive/30 bg-danger-soft p-3 text-xs text-destructive"
                >
                  <span className="flex items-center gap-2">
                    <AlertCircle className="size-4 shrink-0" aria-hidden />
                    {formatWorkflowApiError(
                      definitionsQuery.error,
                      "خطا در دریافت تعریف‌های گردش‌کار",
                    )}
                  </span>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => void definitionsQuery.refetch()}
                  >
                    تلاش مجدد
                  </Button>
                </div>
              ) : definitions.length === 0 ? (
                <EmptyState
                  icon={Workflow}
                  title="تعریف گردش‌کاری یافت نشد"
                  description="هیچ الگوی گردش‌کار فعالی برای این فضای کاری ثبت نشده است."
                />
              ) : (
                <div className="grid grid-cols-1 gap-3 md:grid-cols-2">
                  {definitions.map((def) => (
                    <div
                      key={def.id}
                      className="flex flex-wrap items-center justify-between gap-3 rounded-xl border bg-card/60 p-4 text-xs"
                    >
                      <div className="space-y-1">
                        <div className="flex items-center gap-2">
                          <span className="text-sm font-semibold">{def.name}</span>
                          <StatusBadge tone={def.enabled ? "success" : "neutral"}>
                            {def.enabled ? `نسخه ${def.current_version}` : "غیرفعال"}
                          </StatusBadge>
                        </div>
                        <p className="font-mono text-[11px] text-muted-foreground">
                          {def.template_key}
                        </p>
                      </div>
                      {canStartRun && def.enabled && (
                        <Button
                          type="button"
                          size="sm"
                          onClick={() => {
                            setStartError(null);
                            setStartDefinition(def);
                          }}
                        >
                          <Play className="size-3.5" aria-hidden />
                          شروع اجرا
                        </Button>
                      )}
                    </div>
                  ))}
                </div>
              )}
            </SectionCard>

            <SectionCard
              title="اجراهای گردش‌کار"
              description="پایش وضعیت اجراها، فیلتر بر اساس وضعیت و صفحه\u200cبندی"
              actions={
                !useDemoMode ? (
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => void runsQuery.refetch()}
                    disabled={runsQuery.isFetching}
                  >
                    <RefreshCw className="size-3.5" aria-hidden />
                    به‌روزرسانی
                  </Button>
                ) : undefined
              }
            >
              <div className="mb-4 grid grid-cols-1 gap-3 sm:grid-cols-3">
                <div className="space-y-1.5">
                  <Label htmlFor="wf-filter-status">فیلتر وضعیت</Label>
                  <Select
                    value={statusFilter}
                    onValueChange={(val) => {
                      setStatusFilter(val as WorkflowRunStatus | "all");
                      setPageOffset(0);
                    }}
                  >
                    <SelectTrigger id="wf-filter-status">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="all">همه وضعیت‌ها</SelectItem>
                      {WORKFLOW_RUN_FILTER_STATUSES.map((st) => (
                        <SelectItem key={st} value={st}>
                          {WORKFLOW_RUN_STATUS_META[st].label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="wf-filter-site">فیلتر سایت</Label>
                  <Select
                    value={siteFilter}
                    onValueChange={(val) => {
                      setSiteFilter(val);
                      setPageOffset(0);
                    }}
                  >
                    <SelectTrigger id="wf-filter-site">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="all">همه سایت‌ها</SelectItem>
                      {siteOptions.map((site) => (
                        <SelectItem key={site.id} value={site.id}>
                          {site.label}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>

                <div className="space-y-1.5">
                  <Label htmlFor="wf-filter-project">شناسه پروژه</Label>
                  <Input
                    id="wf-filter-project"
                    value={projectFilter}
                    onChange={(e) => {
                      setProjectFilter(e.target.value);
                      setPageOffset(0);
                    }}
                    placeholder="فیلتر بر اساس project_id..."
                    dir="ltr"
                  />
                </div>
              </div>

              {!useDemoMode && runsQuery.isLoading ? (
                <div className="space-y-2" aria-label="در حال بارگذاری اجراها">
                  <Skeleton className="h-12 w-full rounded-lg" />
                  <Skeleton className="h-12 w-full rounded-lg" />
                  <Skeleton className="h-12 w-full rounded-lg" />
                </div>
              ) : !useDemoMode && runsQuery.error ? (
                <div
                  role="alert"
                  className="flex items-center justify-between gap-3 rounded-lg border border-destructive/30 bg-danger-soft p-3 text-xs text-destructive"
                >
                  <span className="flex items-center gap-2">
                    <AlertCircle className="size-4 shrink-0" aria-hidden />
                    {formatWorkflowApiError(runsQuery.error, "خطا در دریافت فهرست اجراها")}
                  </span>
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => void runsQuery.refetch()}
                  >
                    تلاش مجدد
                  </Button>
                </div>
              ) : runs.length === 0 ? (
                <EmptyState
                  icon={Workflow}
                  title="اجرای گردش‌کاری یافت نشد"
                  description="با فیلترهای فعلی هیچ اجرای گردش‌کاری در فضای کاری ثبت نشده است."
                />
              ) : (
                <>
                  <div className="overflow-x-auto rounded-lg border">
                    <Table>
                      <TableHeader>
                        <TableRow>
                          <TableHead>شناسه اجرا</TableHead>
                          <TableHead>وضعیت</TableHead>
                          <TableHead>مرحله فعلی</TableHead>
                          <TableHead>پروژه</TableHead>
                          <TableHead>تلاش / نسخه</TableHead>
                          <TableHead>آخرین به‌روزرسانی</TableHead>
                          <TableHead className="text-end">جزئیات</TableHead>
                        </TableRow>
                      </TableHeader>
                      <TableBody>
                        {runs.map((run) => {
                          const meta = WORKFLOW_RUN_STATUS_META[run.status];
                          return (
                            <TableRow key={run.id}>
                              <TableCell className="font-mono text-xs">{run.id}</TableCell>
                              <TableCell>
                                <StatusBadge tone={meta.tone}>{meta.label}</StatusBadge>
                              </TableCell>
                              <TableCell className="text-xs">
                                {formatStepLabel(run.current_step_key)}
                              </TableCell>
                              <TableCell className="font-mono text-xs">{run.project_id}</TableCell>
                              <TableCell className="text-xs text-muted-foreground">
                                تلاش {run.attempt_count} · نسخه {run.version}
                              </TableCell>
                              <TableCell className="text-xs text-muted-foreground">
                                {formatWorkflowDateTime(run.updated_at)}
                              </TableCell>
                              <TableCell className="text-end">
                                <Button
                                  type="button"
                                  size="sm"
                                  variant="ghost"
                                  onClick={() => {
                                    setControlError(null);
                                    setSelectedRunId(run.id);
                                  }}
                                >
                                  <Eye className="size-3.5" aria-hidden />
                                  مشاهده
                                </Button>
                              </TableCell>
                            </TableRow>
                          );
                        })}
                      </TableBody>
                    </Table>
                  </div>

                  {!useDemoMode && (hasPrevPage || hasNextPage) && (
                    <div className="mt-4 flex items-center justify-between text-xs text-muted-foreground">
                      <span>
                        نمایش از {pageOffset + 1} تا {pageOffset + runs.length}
                      </span>
                      <div className="flex items-center gap-2">
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          disabled={!hasPrevPage}
                          onClick={() => setPageOffset((prev) => Math.max(0, prev - PAGE_SIZE))}
                        >
                          <ChevronRight className="size-3.5" aria-hidden />
                          صفحه قبل
                        </Button>
                        <Button
                          type="button"
                          size="sm"
                          variant="outline"
                          disabled={!hasNextPage}
                          onClick={() => setPageOffset((prev) => prev + PAGE_SIZE)}
                        >
                          صفحه بعد
                          <ChevronLeft className="size-3.5" aria-hidden />
                        </Button>
                      </div>
                    </div>
                  )}
                </>
              )}
            </SectionCard>
          </TabsContent>

          <TabsContent value="approvals">
            <WorkflowApprovalInbox
              approvals={inboxApprovals}
              isLoading={!useDemoMode && approvalInboxQuery.isLoading}
              errorMessage={
                !useDemoMode && approvalInboxQuery.error
                  ? formatWorkflowApiError(
                      approvalInboxQuery.error,
                      "خطا در دریافت صندوق تاییدیه‌ها",
                    )
                  : null
              }
              userRole={userRole}
              isDemoMode={useDemoMode}
              onRefresh={() => void approvalInboxQuery.refetch()}
              onInspectRun={(runId) => {
                setControlError(null);
                setSelectedRunId(runId);
              }}
              onDecide={(approval, decision) => {
                setApprovalError(null);
                setApprovalDialogState({ approval, decision });
              }}
            />
          </TabsContent>
        </Tabs>
      )}

      <WorkflowApprovalDecisionDialog
        approval={approvalDialogState.approval}
        decision={approvalDialogState.decision}
        userRole={userRole}
        isSubmitting={approvalDecisionMutation.isPending}
        errorMessage={approvalError}
        onClose={() => {
          setApprovalError(null);
          setApprovalDialogState({ approval: null, decision: null });
        }}
        onConfirm={(approval, decision, reason) => {
          if (useDemoMode) return;
          approvalDecisionMutation.mutate({
            approvalId: approval.id,
            decision,
            expectedVersion: approval.version,
            reason,
          });
        }}
      />

      <WorkflowStartDialog
        definition={startDefinition}
        sites={siteOptions}
        isSubmitting={startRunMutation.isPending}
        errorMessage={startError}
        onClose={() => {
          setStartError(null);
          setStartDefinition(null);
        }}
        onStart={async (body) => {
          if (useDemoMode) return;
          await startRunMutation.mutateAsync(body);
        }}
      />
    </>
  );
}

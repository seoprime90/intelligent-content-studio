import {
  AlertTriangle,
  ArrowRight,
  CheckCircle2,
  Clock,
  RefreshCw,
  ShieldAlert,
  XCircle,
} from "lucide-react";
import { EmptyState } from "@/components/common/EmptyState";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import type {
  WorkflowApprovalRequestDto,
  WorkflowEventDto,
  WorkflowRecoverAction,
  WorkflowRunDto,
} from "@/types/workflows";
import { WorkflowEventTimeline } from "./WorkflowEventTimeline";
import {
  formatStepLabel,
  formatWorkflowDateTime,
  hasRequiredApprovalRole,
  isApprovalExpired,
  WORKFLOW_APPROVAL_STATUS_META,
  WORKFLOW_ROLE_LABELS,
  WORKFLOW_RUN_STATUS_META,
  WORKFLOW_STEP_STATUS_META,
  WORKFLOW_TARGET_TYPE_LABELS,
} from "./workflowLabels";
import { type WorkflowControlAction, WorkflowRunControls } from "./WorkflowRunControls";

interface WorkflowRunDetailPanelProps {
  run: WorkflowRunDto | null;
  events: WorkflowEventDto[];
  isLoadingRun: boolean;
  isLoadingEvents: boolean;
  runError: string | null;
  eventsError: string | null;
  controlError: string | null;
  isControlPending: boolean;
  userRole: string | null | undefined;
  isDemoMode: boolean;
  onBack: () => void;
  onRefresh: () => void;
  onRetryEvents: () => void;
  onExecuteControl: (payload: {
    action: WorkflowControlAction;
    expectedVersion: number;
    reason: string | null;
    recoverAction?: WorkflowRecoverAction;
  }) => Promise<void>;
  onOpenApprovalDecision: (
    approval: WorkflowApprovalRequestDto,
    decision: "approved" | "rejected",
  ) => void;
}

export function WorkflowRunDetailPanel({
  run,
  events,
  isLoadingRun,
  isLoadingEvents,
  runError,
  eventsError,
  controlError,
  isControlPending,
  userRole,
  isDemoMode,
  onBack,
  onRefresh,
  onRetryEvents,
  onExecuteControl,
  onOpenApprovalDecision,
}: WorkflowRunDetailPanelProps) {
  if (isLoadingRun) {
    return (
      <SectionCard title="جزئیات اجرای گردش‌کار" description="در حال دریافت اطلاعات...">
        <div className="space-y-3">
          <Skeleton className="h-20 w-full rounded-lg" />
          <Skeleton className="h-40 w-full rounded-lg" />
        </div>
      </SectionCard>
    );
  }

  if (runError) {
    return (
      <SectionCard
        title="خطا در دریافت جزئیات اجرا"
        actions={
          <Button type="button" size="sm" variant="outline" onClick={onBack}>
            <ArrowRight className="size-3.5" aria-hidden />
            بازگشت به فهرست
          </Button>
        }
      >
        <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-destructive/30 bg-danger-soft p-4 text-sm text-destructive">
          <span>{runError}</span>
          <Button type="button" size="sm" variant="outline" onClick={onRefresh}>
            <RefreshCw className="size-3.5" aria-hidden />
            تلاش مجدد
          </Button>
        </div>
      </SectionCard>
    );
  }

  if (!run) {
    return null;
  }

  const runMeta = WORKFLOW_RUN_STATUS_META[run.status];
  const steps = run.steps ?? [];
  const approvals = run.approvals ?? [];

  return (
    <div className="space-y-6">
      <SectionCard
        title={`اجرای گردش‌کار: ${run.id}`}
        description={`نسخه خوشه‌بندی قفل خوش‌بینانه: ${run.version} | تعداد تلاش‌ها: ${run.attempt_count}`}
        actions={
          <div className="flex flex-wrap items-center gap-2">
            <Button type="button" size="sm" variant="outline" onClick={onRefresh}>
              <RefreshCw className="size-3.5" aria-hidden />
              به‌روزرسانی
            </Button>
            <Button type="button" size="sm" variant="ghost" onClick={onBack}>
              <ArrowRight className="size-3.5" aria-hidden />
              بازگشت
            </Button>
          </div>
        }
      >
        <div className="space-y-5">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b pb-4">
            <div className="flex flex-wrap items-center gap-2">
              <StatusBadge tone={runMeta.tone}>{runMeta.label}</StatusBadge>
              {run.current_step_key && (
                <span className="rounded-md border bg-muted/50 px-2.5 py-0.5 text-xs">
                  مرحله فعلی: <strong>{formatStepLabel(run.current_step_key)}</strong>
                </span>
              )}
            </div>
            <WorkflowRunControls
              run={run}
              userRole={userRole}
              isDemoMode={isDemoMode}
              isPending={isControlPending}
              errorMessage={controlError}
              onExecuteControl={onExecuteControl}
            />
          </div>

          {(run.status === "requires_attention" || run.error_code || run.error_message) && (
            <div
              role="alert"
              className="flex items-start gap-3 rounded-lg border border-destructive/30 bg-danger-soft p-4 text-xs text-destructive"
            >
              {run.status === "requires_attention" ? (
                <ShieldAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
              ) : (
                <AlertTriangle className="mt-0.5 size-4 shrink-0" aria-hidden />
              )}
              <div className="space-y-1">
                <p className="font-semibold">
                  {run.status === "requires_attention"
                    ? "این اجرا نیازمند بررسی و بازیابی اپراتور است"
                    : "خطای ثبت‌شده در اجرا"}
                </p>
                {run.error_code && (
                  <p className="font-mono text-[11px]">کد خطا: {run.error_code}</p>
                )}
                {run.error_message && <p className="leading-6">{run.error_message}</p>}
              </div>
            </div>
          )}

          <dl className="grid grid-cols-1 gap-3 text-xs sm:grid-cols-2 lg:grid-cols-4">
            <div className="rounded-lg border bg-muted/20 p-3">
              <dt className="text-muted-foreground">شناسه پروژه</dt>
              <dd className="mt-1 font-mono font-medium">{run.project_id}</dd>
            </div>
            <div className="rounded-lg border bg-muted/20 p-3">
              <dt className="text-muted-foreground">شناسه سایت</dt>
              <dd className="mt-1 font-mono font-medium">{run.site_id}</dd>
            </div>
            <div className="rounded-lg border bg-muted/20 p-3">
              <dt className="text-muted-foreground">شروع اجرا</dt>
              <dd className="mt-1 font-medium">{formatWorkflowDateTime(run.started_at)}</dd>
            </div>
            <div className="rounded-lg border bg-muted/20 p-3">
              <dt className="text-muted-foreground">پایان اجرا</dt>
              <dd className="mt-1 font-medium">{formatWorkflowDateTime(run.finished_at)}</dd>
            </div>
            <div className="rounded-lg border bg-muted/20 p-3">
              <dt className="text-muted-foreground">ایجادشده در</dt>
              <dd className="mt-1 font-medium">{formatWorkflowDateTime(run.created_at)}</dd>
            </div>
            <div className="rounded-lg border bg-muted/20 p-3">
              <dt className="text-muted-foreground">آخرین به‌روزرسانی</dt>
              <dd className="mt-1 font-medium">{formatWorkflowDateTime(run.updated_at)}</dd>
            </div>
            <div className="rounded-lg border bg-muted/20 p-3 sm:col-span-2">
              <dt className="text-muted-foreground">نسخه تعریف گردش‌کار</dt>
              <dd className="mt-1 truncate font-mono font-medium">{run.definition_version_id}</dd>
            </div>
          </dl>
        </div>
      </SectionCard>

      <SectionCard
        title="خط زمانی مراحل اجرا"
        description="وضعیت گام‌به‌گام مراحل اجرا و تلاش‌های ثبت‌شده"
      >
        {steps.length === 0 ? (
          <EmptyState
            icon={Clock}
            title="مرحله‌ای ثبت نشده است"
            description="هنوز مرحله‌ای برای این اجرای گردش‌کار آغاز نشده است."
          />
        ) : (
          <ol className="space-y-3">
            {steps.map((step) => {
              const stepMeta = WORKFLOW_STEP_STATUS_META[step.status];
              return (
                <li
                  key={step.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3 text-xs"
                >
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold">{formatStepLabel(step.step_key)}</span>
                      <StatusBadge tone={stepMeta.tone}>{stepMeta.label}</StatusBadge>
                      <span className="rounded bg-muted px-1.5 py-0.5 text-[11px] text-muted-foreground">
                        تلاش {step.attempt}
                      </span>
                    </div>
                    {step.error_code && (
                      <p className="font-mono text-[11px] text-destructive">
                        کد خطا: {step.error_code}
                      </p>
                    )}
                    {step.domain_job_id && (
                      <p className="font-mono text-[11px] text-muted-foreground">
                        شناسه کار دامنه: {step.domain_job_id}
                      </p>
                    )}
                  </div>
                  <div className="flex flex-col items-end gap-1 text-[11px] text-muted-foreground">
                    <span>شروع: {formatWorkflowDateTime(step.started_at)}</span>
                    <span>پایان: {formatWorkflowDateTime(step.finished_at)}</span>
                  </div>
                </li>
              );
            })}
          </ol>
        )}
      </SectionCard>

      {approvals.length > 0 && (
        <SectionCard
          title="درخواست‌های تایید این اجرا"
          description="درخواست‌های تایید انسانی مرتبط با این گردش‌کار"
        >
          <div className="space-y-3">
            {approvals.map((appr) => {
              const apprMeta = WORKFLOW_APPROVAL_STATUS_META[appr.status];
              const expired = appr.status === "expired" || isApprovalExpired(appr.expires_at);
              const roleAllowed = hasRequiredApprovalRole(userRole, appr.required_role);
              const canAct = appr.status === "pending" && !expired && roleAllowed && !isDemoMode;

              return (
                <div
                  key={appr.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3 text-xs"
                >
                  <div className="space-y-1">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="font-semibold">
                        {WORKFLOW_TARGET_TYPE_LABELS[appr.target_type]}
                      </span>
                      <StatusBadge tone={apprMeta.tone}>{apprMeta.label}</StatusBadge>
                      <span className="text-muted-foreground">
                        ({formatStepLabel(appr.step_key)})
                      </span>
                    </div>
                    <div className="flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground">
                      <span>نقش مورد نیاز: {WORKFLOW_ROLE_LABELS[appr.required_role]}</span>
                      <span>نسخه: {appr.version}</span>
                      <span>انقضا: {formatWorkflowDateTime(appr.expires_at)}</span>
                    </div>
                    {appr.decision_reason && (
                      <p className="text-[11px] text-muted-foreground">
                        دلیل تصمیم: {appr.decision_reason}
                      </p>
                    )}
                  </div>

                  {appr.status === "pending" && (
                    <div className="flex items-center gap-2">
                      <Button
                        type="button"
                        size="sm"
                        disabled={!canAct}
                        onClick={() => onOpenApprovalDecision(appr, "approved")}
                      >
                        <CheckCircle2 className="size-3.5" aria-hidden />
                        تایید
                      </Button>
                      <Button
                        type="button"
                        size="sm"
                        variant="destructive"
                        disabled={!canAct}
                        onClick={() => onOpenApprovalDecision(appr, "rejected")}
                      >
                        <XCircle className="size-3.5" aria-hidden />
                        رد
                      </Button>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </SectionCard>
      )}

      <SectionCard
        title="خط زمانی رویدادها و ممیزی"
        description="رویدادهای ثبت‌شده برای این اجرا (داده‌های حساس پنهان‌سازی شده‌اند)"
      >
        <WorkflowEventTimeline
          events={events}
          isLoading={isLoadingEvents}
          errorMessage={eventsError}
          onRetry={onRetryEvents}
        />
      </SectionCard>
    </div>
  );
}

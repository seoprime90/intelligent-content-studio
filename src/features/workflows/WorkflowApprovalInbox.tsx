import { AlertCircle, CheckCircle2, Clock, Eye, Inbox, RefreshCw, XCircle } from "lucide-react";
import { EmptyState } from "@/components/common/EmptyState";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import type { WorkflowApprovalRequestDto } from "@/types/workflows";
import {
  formatStepLabel,
  formatWorkflowDateTime,
  hasRequiredApprovalRole,
  isApprovalExpired,
  WORKFLOW_APPROVAL_STATUS_META,
  WORKFLOW_ROLE_LABELS,
  WORKFLOW_TARGET_TYPE_LABELS,
} from "./workflowLabels";

interface WorkflowApprovalInboxProps {
  approvals: WorkflowApprovalRequestDto[];
  isLoading: boolean;
  errorMessage: string | null;
  userRole: string | null | undefined;
  isDemoMode: boolean;
  onRefresh: () => void;
  onInspectRun: (runId: string) => void;
  onDecide: (approval: WorkflowApprovalRequestDto, decision: "approved" | "rejected") => void;
}

export function WorkflowApprovalInbox({
  approvals,
  isLoading,
  errorMessage,
  userRole,
  isDemoMode,
  onRefresh,
  onInspectRun,
  onDecide,
}: WorkflowApprovalInboxProps) {
  return (
    <SectionCard
      title="صندوق تاییدیه‌های در انتظار"
      description="درخواست‌های تایید انسانی برای مراحل تولید محتوا و دروازه پیش‌نویس وردپرس"
      actions={
        <Button type="button" size="sm" variant="outline" onClick={onRefresh} disabled={isLoading}>
          <RefreshCw className="size-3.5" aria-hidden />
          به‌روزرسانی
        </Button>
      }
    >
      {isLoading ? (
        <div className="space-y-3" aria-label="در حال بارگذاری تاییدیه‌ها">
          <Skeleton className="h-20 w-full rounded-lg" />
          <Skeleton className="h-20 w-full rounded-lg" />
        </div>
      ) : errorMessage ? (
        <div
          role="alert"
          className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-destructive/30 bg-danger-soft p-4 text-xs text-destructive"
        >
          <div className="flex items-center gap-2">
            <AlertCircle className="size-4 shrink-0" aria-hidden />
            <span>{errorMessage}</span>
          </div>
          <Button type="button" size="sm" variant="outline" onClick={onRefresh}>
            تلاش مجدد
          </Button>
        </div>
      ) : approvals.length === 0 ? (
        <EmptyState
          icon={Inbox}
          title="درخواست تاییدی در انتظار نیست"
          description="در حال حاضر هیچ درخواست تایید در صف انتظار فضای کاری وجود ندارد."
        />
      ) : (
        <div className="space-y-3">
          {approvals.map((appr) => {
            const expired = appr.status === "expired" || isApprovalExpired(appr.expires_at);
            const statusMeta = expired
              ? WORKFLOW_APPROVAL_STATUS_META.expired
              : WORKFLOW_APPROVAL_STATUS_META[appr.status];
            const roleAllowed = hasRequiredApprovalRole(userRole, appr.required_role);
            const canDecide = appr.status === "pending" && !expired && roleAllowed && !isDemoMode;

            return (
              <div
                key={appr.id}
                className="flex flex-col gap-3 rounded-xl border bg-card p-4 text-xs sm:flex-row sm:items-center sm:justify-between"
              >
                <div className="space-y-1.5">
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="text-sm font-semibold">
                      {WORKFLOW_TARGET_TYPE_LABELS[appr.target_type]}
                    </span>
                    <StatusBadge tone={statusMeta.tone}>{statusMeta.label}</StatusBadge>
                    <span className="rounded bg-muted px-2 py-0.5 text-[11px]">
                      مرحله: {formatStepLabel(appr.step_key)}
                    </span>
                  </div>

                  <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-[11px] text-muted-foreground">
                    <span>
                      اجرا: <span className="font-mono text-foreground">{appr.run_id}</span>
                    </span>
                    <span>
                      شناسه هدف: <span className="font-mono text-foreground">{appr.target_id}</span>
                    </span>
                    <span>
                      نقش مورد نیاز:{" "}
                      <strong className="text-foreground">
                        {WORKFLOW_ROLE_LABELS[appr.required_role]}
                      </strong>
                    </span>
                    <span>نسخه: {appr.version}</span>
                  </div>

                  <div className="flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground">
                    <span className="inline-flex items-center gap-1">
                      <Clock className="size-3.5" aria-hidden />
                      درخواست: {formatWorkflowDateTime(appr.requested_at)}
                    </span>
                    <span className={expired ? "font-semibold text-destructive" : undefined}>
                      انقضا: {formatWorkflowDateTime(appr.expires_at)}
                    </span>
                  </div>
                </div>

                <div className="flex flex-wrap items-center gap-2">
                  <Button
                    type="button"
                    size="sm"
                    variant="outline"
                    onClick={() => onInspectRun(appr.run_id)}
                  >
                    <Eye className="size-3.5" aria-hidden />
                    مشاهده اجرا
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    disabled={!canDecide}
                    onClick={() => onDecide(appr, "approved")}
                  >
                    <CheckCircle2 className="size-3.5" aria-hidden />
                    تایید
                  </Button>
                  <Button
                    type="button"
                    size="sm"
                    variant="destructive"
                    disabled={!canDecide}
                    onClick={() => onDecide(appr, "rejected")}
                  >
                    <XCircle className="size-3.5" aria-hidden />
                    رد
                  </Button>
                </div>
              </div>
            );
          })}
        </div>
      )}
    </SectionCard>
  );
}

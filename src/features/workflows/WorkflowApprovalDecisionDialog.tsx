import { useEffect, useState } from "react";
import { AlertCircle, CheckCircle2, Clock, XCircle } from "lucide-react";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { Label } from "@/components/ui/label";
import { Textarea } from "@/components/ui/textarea";
import type { WorkflowApprovalRequestDto } from "@/types/workflows";
import {
  formatStepLabel,
  formatWorkflowDateTime,
  hasRequiredApprovalRole,
  isApprovalExpired,
  WORKFLOW_ROLE_LABELS,
  WORKFLOW_TARGET_TYPE_LABELS,
} from "./workflowLabels";

interface WorkflowApprovalDecisionDialogProps {
  approval: WorkflowApprovalRequestDto | null;
  decision: "approved" | "rejected" | null;
  userRole: string | null | undefined;
  isSubmitting: boolean;
  errorMessage: string | null;
  onClose: () => void;
  onConfirm: (
    approval: WorkflowApprovalRequestDto,
    decision: "approved" | "rejected",
    reason: string | null,
  ) => void;
}

export function WorkflowApprovalDecisionDialog({
  approval,
  decision,
  userRole,
  isSubmitting,
  errorMessage,
  onClose,
  onConfirm,
}: WorkflowApprovalDecisionDialogProps) {
  const [reason, setReason] = useState("");

  useEffect(() => {
    setReason("");
  }, [approval?.id, decision]);

  if (!approval || !decision) {
    return null;
  }

  const expired = approval.status === "expired" || isApprovalExpired(approval.expires_at);
  const roleAllowed = hasRequiredApprovalRole(userRole, approval.required_role);
  const isApprove = decision === "approved";

  return (
    <Dialog open={Boolean(approval && decision)} onOpenChange={(open) => !open && onClose()}>
      <DialogContent className="sm:max-w-lg" dir="rtl">
        <DialogHeader>
          <DialogTitle className="flex items-center gap-2">
            {isApprove ? (
              <CheckCircle2 className="size-5 text-success" aria-hidden />
            ) : (
              <XCircle className="size-5 text-destructive" aria-hidden />
            )}
            <span>{isApprove ? "تایید درخواست گردش‌کار" : "رد درخواست گردش‌کار"}</span>
          </DialogTitle>
          <DialogDescription>
            این تصمیم به‌صورت اتمیک روی گردش‌کار و موجودیت مرتبط ثبت می‌شود (نسخه مورد انتظار:{" "}
            {approval.version}).
          </DialogDescription>
        </DialogHeader>

        <div className="space-y-3 rounded-lg border bg-muted/30 p-3 text-xs">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-muted-foreground">نوع هدف:</span>
            <span className="font-medium">{WORKFLOW_TARGET_TYPE_LABELS[approval.target_type]}</span>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-muted-foreground">مرحله:</span>
            <span className="font-medium">{formatStepLabel(approval.step_key)}</span>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-muted-foreground">نقش مورد نیاز:</span>
            <StatusBadge tone={roleAllowed ? "info" : "danger"}>
              {WORKFLOW_ROLE_LABELS[approval.required_role]}
            </StatusBadge>
          </div>
          <div className="flex flex-wrap items-center justify-between gap-2">
            <span className="text-muted-foreground">انقضا:</span>
            <span className="inline-flex items-center gap-1 font-medium">
              <Clock className="size-3.5 text-muted-foreground" aria-hidden />
              {formatWorkflowDateTime(approval.expires_at)}
            </span>
          </div>
        </div>

        {expired && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-danger-soft p-3 text-xs text-destructive"
          >
            <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden />
            <span>
              مهلت این درخواست تایید به پایان رسیده است. لطفاً از طریق بازیابی اجرا اقدام کنید.
            </span>
          </div>
        )}

        {!roleAllowed && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-danger-soft p-3 text-xs text-destructive"
          >
            <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden />
            <span>
              نقش فعلی شما برای تصمیم‌گیری درباره این درخواست کافی نیست (نقش مورد نیاز:{" "}
              {WORKFLOW_ROLE_LABELS[approval.required_role]}).
            </span>
          </div>
        )}

        {errorMessage && (
          <div
            role="alert"
            className="flex items-start gap-2 rounded-lg border border-destructive/30 bg-danger-soft p-3 text-xs text-destructive"
          >
            <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden />
            <span>{errorMessage}</span>
          </div>
        )}

        <div className="space-y-2">
          <Label htmlFor="wf-approval-reason">دلیل تصمیم (اختیاری)</Label>
          <Textarea
            id="wf-approval-reason"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            maxLength={500}
            rows={3}
            placeholder={
              isApprove
                ? "توضیح اختیاری برای تایید این مرحله..."
                : "دلیل رد یا نکات اصلاحی را بنویسید..."
            }
            disabled={isSubmitting}
          />
          <p className="text-[11px] text-muted-foreground">{reason.length} / ۵۰۰ کاراکتر</p>
        </div>

        <DialogFooter className="gap-2 sm:justify-start">
          <Button
            type="button"
            variant={isApprove ? "default" : "destructive"}
            disabled={isSubmitting || expired || !roleAllowed}
            onClick={() => onConfirm(approval, decision, reason.trim() || null)}
          >
            {isSubmitting ? "در حال ثبت..." : isApprove ? "تایید نهایی" : "رد نهایی"}
          </Button>
          <Button type="button" variant="outline" onClick={onClose} disabled={isSubmitting}>
            انصراف
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}

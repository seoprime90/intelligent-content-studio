import { useState } from "react";
import { AlertCircle, Pause, Play, RotateCcw, XOctagon } from "lucide-react";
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
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import type { WorkflowRecoverAction, WorkflowRunDto } from "@/types/workflows";
import {
  canCancelRun,
  canPauseRun,
  canRecoverRun,
  canResumeRun,
  canUserEditWorkflows,
  canUserRecoverWorkflows,
  WORKFLOW_RECOVER_ACTION_LABELS,
} from "./workflowLabels";

export type WorkflowControlAction = "pause" | "resume" | "cancel" | "recover";

interface WorkflowRunControlsProps {
  run: WorkflowRunDto;
  userRole: string | null | undefined;
  isDemoMode: boolean;
  isPending: boolean;
  errorMessage: string | null;
  onExecuteControl: (payload: {
    action: WorkflowControlAction;
    expectedVersion: number;
    reason: string | null;
    recoverAction?: WorkflowRecoverAction;
  }) => Promise<void>;
}

const ACTION_TITLES: Record<WorkflowControlAction, string> = {
  pause: "توقف موقت اجرای گردش‌کار",
  resume: "ادامه اجرای گردش‌کار",
  cancel: "لغو اجرای گردش‌کار",
  recover: "بازیابی اجرای نیازمند بررسی",
};

const ACTION_DESCRIPTIONS: Record<WorkflowControlAction, string> = {
  pause: "اجرای گردش‌کار در وضعیت متوقف‌شده قرار می‌گیرد و پس از بررسی قابل ادامه است.",
  resume: "اجرای گردش‌کار مجدداً در صف اجرا قرار می‌گیرد.",
  cancel: "اجرا به‌صورت کامل لغو شده و درخواست‌های تایید باز نیز لغو می‌شوند.",
  recover: "برای خروج از وضعیت نیازمند بررسی، یکی از گزینه‌های بازیابی را انتخاب کنید.",
};

export function WorkflowRunControls({
  run,
  userRole,
  isDemoMode,
  isPending,
  errorMessage,
  onExecuteControl,
}: WorkflowRunControlsProps) {
  const [activeAction, setActiveAction] = useState<WorkflowControlAction | null>(null);
  const [reason, setReason] = useState("");
  const [recoverAction, setRecoverAction] = useState<WorkflowRecoverAction>("reopen_approval");

  const canEdit = canUserEditWorkflows(userRole);
  const canRecover = canUserRecoverWorkflows(userRole);

  const showPause = canEdit && canPauseRun(run.status);
  const showResume = canEdit && canResumeRun(run.status);
  const showCancel = canEdit && canCancelRun(run.status);
  const showRecover = canRecover && canRecoverRun(run.status);

  if (!showPause && !showResume && !showCancel && !showRecover) {
    return null;
  }

  function openDialog(action: WorkflowControlAction) {
    setReason("");
    setRecoverAction("reopen_approval");
    setActiveAction(action);
  }

  async function handleConfirm() {
    if (!activeAction) return;
    try {
      await onExecuteControl({
        action: activeAction,
        expectedVersion: run.version,
        reason: reason.trim() || null,
        ...(activeAction === "recover" ? { recoverAction } : {}),
      });
      setActiveAction(null);
    } catch {
      // Keep dialog open so parent-supplied errorMessage remains visible.
    }
  }

  return (
    <>
      <div className="flex flex-wrap items-center gap-2">
        {showPause && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={isPending || isDemoMode}
            onClick={() => openDialog("pause")}
          >
            <Pause className="size-3.5" aria-hidden />
            توقف موقت
          </Button>
        )}
        {showResume && (
          <Button
            type="button"
            variant="outline"
            size="sm"
            disabled={isPending || isDemoMode}
            onClick={() => openDialog("resume")}
          >
            <Play className="size-3.5" aria-hidden />
            ادامه اجرا
          </Button>
        )}
        {showRecover && (
          <Button
            type="button"
            variant="default"
            size="sm"
            disabled={isPending || isDemoMode}
            onClick={() => openDialog("recover")}
          >
            <RotateCcw className="size-3.5" aria-hidden />
            بازیابی اجرا
          </Button>
        )}
        {showCancel && (
          <Button
            type="button"
            variant="destructive"
            size="sm"
            disabled={isPending || isDemoMode}
            onClick={() => openDialog("cancel")}
          >
            <XOctagon className="size-3.5" aria-hidden />
            لغو اجرا
          </Button>
        )}
      </div>

      <Dialog open={Boolean(activeAction)} onOpenChange={(open) => !open && setActiveAction(null)}>
        <DialogContent className="sm:max-w-md" dir="rtl">
          <DialogHeader>
            <DialogTitle>{activeAction ? ACTION_TITLES[activeAction] : ""}</DialogTitle>
            <DialogDescription>
              {activeAction ? ACTION_DESCRIPTIONS[activeAction] : ""} (نسخه فعلی: {run.version})
            </DialogDescription>
          </DialogHeader>

          {activeAction === "recover" && (
            <div className="space-y-2">
              <Label htmlFor="wf-recover-action">اقدام بازیابی</Label>
              <Select
                value={recoverAction}
                onValueChange={(val) => setRecoverAction(val as WorkflowRecoverAction)}
              >
                <SelectTrigger id="wf-recover-action">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="reopen_approval">
                    {WORKFLOW_RECOVER_ACTION_LABELS.reopen_approval}
                  </SelectItem>
                  <SelectItem value="cancel">{WORKFLOW_RECOVER_ACTION_LABELS.cancel}</SelectItem>
                </SelectContent>
              </Select>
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
            <Label htmlFor="wf-control-reason">دلیل (اختیاری)</Label>
            <Textarea
              id="wf-control-reason"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
              maxLength={500}
              rows={3}
              placeholder="توضیحی برای ثبت در تاریخچه ممیزی وارد کنید..."
              disabled={isPending}
            />
          </div>

          <DialogFooter className="gap-2 sm:justify-start">
            <Button
              type="button"
              variant={activeAction === "cancel" ? "destructive" : "default"}
              disabled={isPending}
              onClick={handleConfirm}
            >
              {isPending ? "در حال ارسال..." : "تایید و اجرا"}
            </Button>
            <Button
              type="button"
              variant="outline"
              disabled={isPending}
              onClick={() => setActiveAction(null)}
            >
              انصراف
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}

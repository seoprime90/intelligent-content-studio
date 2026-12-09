import { Activity, AlertCircle, RefreshCw } from "lucide-react";
import { EmptyState } from "@/components/common/EmptyState";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Skeleton } from "@/components/ui/skeleton";
import type { WorkflowEventDto } from "@/types/workflows";
import { formatStepLabel, formatWorkflowDateTime, sanitizeEventDetails } from "./workflowLabels";

interface WorkflowEventTimelineProps {
  events: WorkflowEventDto[];
  isLoading: boolean;
  errorMessage: string | null;
  onRetry?: () => void;
}

export function WorkflowEventTimeline({
  events,
  isLoading,
  errorMessage,
  onRetry,
}: WorkflowEventTimelineProps) {
  if (isLoading) {
    return (
      <div className="space-y-2" aria-label="در حال بارگذاری رویدادها">
        <Skeleton className="h-14 w-full rounded-lg" />
        <Skeleton className="h-14 w-full rounded-lg" />
        <Skeleton className="h-14 w-full rounded-lg" />
      </div>
    );
  }

  if (errorMessage) {
    return (
      <div
        role="alert"
        className="flex flex-wrap items-center justify-between gap-2 rounded-lg border border-destructive/30 bg-danger-soft p-3 text-xs text-destructive"
      >
        <div className="flex items-center gap-2">
          <AlertCircle className="size-4 shrink-0" aria-hidden />
          <span>{errorMessage}</span>
        </div>
        {onRetry && (
          <Button type="button" size="sm" variant="outline" onClick={onRetry}>
            <RefreshCw className="size-3.5" aria-hidden />
            تلاش مجدد
          </Button>
        )}
      </div>
    );
  }

  if (events.length === 0) {
    return (
      <EmptyState
        icon={Activity}
        title="رویدادی ثبت نشده است"
        description="هنوز رویداد ممیزی برای این اجرای گردش‌کار ثبت نشده است."
      />
    );
  }

  return (
    <ol className="space-y-3">
      {events.map((evt) => {
        const safeDetails = sanitizeEventDetails(evt.details_json);
        return (
          <li
            key={evt.id}
            className="rounded-lg border bg-card/60 p-3 text-xs transition-colors hover:bg-muted/20"
          >
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="flex flex-wrap items-center gap-2">
                <StatusBadge tone="neutral">{evt.event_type}</StatusBadge>
                {evt.step_key && (
                  <span className="rounded bg-muted px-2 py-0.5 text-[11px] font-medium">
                    {formatStepLabel(evt.step_key)}
                  </span>
                )}
              </div>
              <time className="text-[11px] text-muted-foreground">
                {formatWorkflowDateTime(evt.created_at)}
              </time>
            </div>
            <div className="mt-2 flex flex-wrap items-center gap-3 text-[11px] text-muted-foreground">
              <span>
                بازیگر: <strong className="text-foreground">{evt.actor_type}</strong>
                {evt.actor_id ? ` (${evt.actor_id})` : ""}
              </span>
            </div>
            {safeDetails.length > 0 && (
              <dl className="mt-2 grid grid-cols-1 gap-1 rounded border bg-muted/20 p-2 sm:grid-cols-2">
                {safeDetails.map(([key, val]) => (
                  <div key={key} className="flex items-baseline gap-1.5 overflow-hidden">
                    <dt className="shrink-0 font-mono text-[11px] text-muted-foreground">{key}:</dt>
                    <dd className="truncate font-mono text-[11px] text-foreground">{val}</dd>
                  </div>
                ))}
              </dl>
            )}
          </li>
        );
      })}
    </ol>
  );
}

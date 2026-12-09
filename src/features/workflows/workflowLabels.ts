import type { StatusTone } from "@/config/lifecycle";
import { IcpeApiError } from "@/lib/api/icpeClient";
import type {
  WorkflowApprovalStatus,
  WorkflowApprovalTargetType,
  WorkflowRecoverAction,
  WorkflowRequiredRole,
  WorkflowRunStatus,
  WorkflowStepStatus,
} from "@/types/workflows";

export const WORKFLOW_RUN_STATUS_META: Record<
  WorkflowRunStatus,
  { label: string; tone: StatusTone }
> = {
  queued: { label: "در صف اجرا", tone: "neutral" },
  running: { label: "در حال اجرا", tone: "info" },
  waiting_approval: { label: "در انتظار تایید", tone: "warning" },
  waiting_external: { label: "در انتظار سرویس بیرونی", tone: "primary" },
  retry_scheduled: { label: "زمان‌بندی تلاش مجدد", tone: "warning" },
  paused: { label: "متوقف‌شده", tone: "neutral" },
  completed: { label: "تکمیل‌شده", tone: "success" },
  failed: { label: "ناموفق", tone: "danger" },
  requires_attention: { label: "نیازمند بررسی اپراتور", tone: "danger" },
  cancelled: { label: "لغوشده", tone: "neutral" },
};

export const WORKFLOW_STEP_STATUS_META: Record<
  WorkflowStepStatus,
  { label: string; tone: StatusTone }
> = {
  pending: { label: "در انتظار", tone: "neutral" },
  running: { label: "در حال اجرا", tone: "info" },
  completed: { label: "تکمیل‌شده", tone: "success" },
  waiting_approval: { label: "در انتظار تایید", tone: "warning" },
  waiting_external: { label: "در انتظار سرویس بیرونی", tone: "primary" },
  retry_scheduled: { label: "تلاش مجدد", tone: "warning" },
  failed: { label: "ناموفق", tone: "danger" },
  skipped: { label: "ردشده", tone: "neutral" },
  requires_attention: { label: "نیازمند بررسی", tone: "danger" },
  cancelled: { label: "لغوشده", tone: "neutral" },
};

export const WORKFLOW_APPROVAL_STATUS_META: Record<
  WorkflowApprovalStatus,
  { label: string; tone: StatusTone }
> = {
  pending: { label: "در انتظار تصمیم", tone: "warning" },
  approved: { label: "تاییدشده", tone: "success" },
  rejected: { label: "ردشده", tone: "danger" },
  cancelled: { label: "لغوشده", tone: "neutral" },
  expired: { label: "منقضی‌شده", tone: "danger" },
};

export const WORKFLOW_TARGET_TYPE_LABELS: Record<WorkflowApprovalTargetType, string> = {
  brief: "بریف محتوا",
  article: "مقاله",
  seo_links: "لینک‌های سئو",
  seo_enrichment: "غنی‌سازی سئو",
  recommendation: "پیشنهاد هوشمند",
  wp_draft_gate: "دروازه پیش‌نویس وردپرس",
};

export const WORKFLOW_ROLE_LABELS: Record<WorkflowRequiredRole, string> = {
  editor: "ویرایشگر یا بالاتر",
  admin: "مدیر یا مالک",
  owner: "مالک فضای کاری",
};

export const WORKFLOW_STEP_LABELS: Record<string, string> = {
  keyword: "انتخاب کلمه کلیدی",
  brief: "تولید و تایید بریف",
  article: "نگارش و تایید مقاله",
  seo: "بهینه‌سازی سئو",
  media_readiness: "آماده‌سازی رسانه",
  wp_draft_gate: "دروازه تایید پیش‌نویس وردپرس",
  wp_draft_create: "ساخت پیش‌نویس در وردپرس",
};

export const WORKFLOW_RECOVER_ACTION_LABELS: Record<WorkflowRecoverAction, string> = {
  reopen_approval: "بازگشایی تاییدیه (مهلت ۷۲ ساعته جدید)",
  cancel: "لغو اجرای گردش‌کار",
};

export const WORKFLOW_RUN_FILTER_STATUSES: WorkflowRunStatus[] = [
  "queued",
  "running",
  "waiting_approval",
  "waiting_external",
  "retry_scheduled",
  "paused",
  "requires_attention",
  "completed",
  "failed",
  "cancelled",
];

/**
 * UI-only capability hints aligned with backend RBAC (`icpe.security.auth`).
 * Backend remains the sole authoritative enforcement point.
 */
export function canUserEditWorkflows(role: string | null | undefined): boolean {
  return role === "owner" || role === "admin" || role === "editor";
}

export function canUserRecoverWorkflows(role: string | null | undefined): boolean {
  return role === "owner" || role === "admin";
}

export function hasRequiredApprovalRole(
  userRole: string | null | undefined,
  requiredRole: WorkflowRequiredRole,
): boolean {
  if (!userRole) return false;
  if (requiredRole === "owner") return userRole === "owner";
  if (requiredRole === "admin") return userRole === "owner" || userRole === "admin";
  return userRole === "owner" || userRole === "admin" || userRole === "editor";
}

export function canPauseRun(status: WorkflowRunStatus): boolean {
  return (
    status === "queued" ||
    status === "running" ||
    status === "waiting_approval" ||
    status === "waiting_external"
  );
}

export function canResumeRun(status: WorkflowRunStatus): boolean {
  return status === "paused";
}

export function canCancelRun(status: WorkflowRunStatus): boolean {
  return (
    status === "queued" ||
    status === "running" ||
    status === "waiting_approval" ||
    status === "waiting_external" ||
    status === "retry_scheduled" ||
    status === "paused"
  );
}

export function canRecoverRun(status: WorkflowRunStatus): boolean {
  return status === "requires_attention";
}

export function isApprovalExpired(expiresAt: string, nowMs = Date.now()): boolean {
  const parsed = Date.parse(expiresAt);
  if (Number.isNaN(parsed)) return false;
  return parsed <= nowMs;
}

export function formatWorkflowDateTime(iso: string | null | undefined): string {
  if (!iso) return "—";
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "—";
  try {
    return new Intl.DateTimeFormat("fa-IR", {
      dateStyle: "medium",
      timeStyle: "short",
    }).format(date);
  } catch {
    return iso;
  }
}

export function formatStepLabel(stepKey: string | null | undefined): string {
  if (!stepKey) return "—";
  return WORKFLOW_STEP_LABELS[stepKey] ?? stepKey;
}

const SENSITIVE_KEY_PATTERN =
  /token|secret|password|passwd|api_key|apikey|authorization|cookie|credential|private_key|session/i;

function normalizeSensitiveKey(key: string): string {
  return key.replace(/[-\s.]+/g, "_").toLowerCase();
}

export function isSensitiveKey(key: string): boolean {
  return SENSITIVE_KEY_PATTERN.test(normalizeSensitiveKey(key));
}

/**
 * Recursively redacts sensitive keys inside nested objects and arrays,
 * guarding against circular references and non-JSON-safe values.
 */
export function redactSensitiveValue(
  value: unknown,
  seen: WeakSet<object> = new WeakSet<object>(),
): unknown {
  if (value === null || value === undefined) {
    return value;
  }
  if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
    return value;
  }
  if (typeof value === "bigint") {
    return value.toString();
  }
  if (typeof value === "function" || typeof value === "symbol") {
    return "[Unsupported]";
  }
  if (value instanceof Date) {
    return Number.isNaN(value.getTime()) ? "[Invalid Date]" : value.toISOString();
  }
  if (typeof value !== "object") {
    return String(value);
  }
  if (seen.has(value)) {
    return "[Circular]";
  }

  seen.add(value);
  try {
    if (Array.isArray(value)) {
      return value.map((item) => {
        const sanitized = redactSensitiveValue(item, seen);
        return sanitized === undefined ? null : sanitized;
      });
    }

    const result: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value)) {
      if (isSensitiveKey(k)) {
        result[k] = "[REDACTED]";
      } else {
        const sanitized = redactSensitiveValue(v, seen);
        if (sanitized !== undefined) {
          result[k] = sanitized;
        }
      }
    }
    return result;
  } finally {
    seen.delete(value);
  }
}

/**
 * Defense-in-depth client redaction for `details_json` in the Event Timeline.
 * Backend already redacts via `_SENSITIVE_KEYS`, and the UI recursively strips
 * any accidentally sensitive keys at every depth before rendering.
 */
export function sanitizeEventDetails(
  details: Record<string, unknown> | null | undefined,
): Array<[string, string]> {
  if (!details || typeof details !== "object" || Array.isArray(details)) return [];
  const entries: Array<[string, string]> = [];
  for (const [key, value] of Object.entries(details)) {
    if (isSensitiveKey(key)) {
      entries.push([key, "[REDACTED]"]);
      continue;
    }
    if (value === null || value === undefined) {
      continue;
    }
    if (typeof value === "string" || typeof value === "number" || typeof value === "boolean") {
      entries.push([key, String(value)]);
      continue;
    }
    const sanitized = redactSensitiveValue(value);
    try {
      entries.push([key, JSON.stringify(sanitized) ?? String(sanitized)]);
    } catch {
      entries.push([key, "[Unserializable]"]);
    }
  }
  return entries;
}

export function isWorkflowFeatureDisabledError(error: unknown): boolean {
  return error instanceof IcpeApiError && error.status === 404;
}

export function formatWorkflowApiError(error: unknown, fallback: string): string {
  if (error instanceof IcpeApiError) {
    if (error.status === 409) {
      if (error.code === "approval_expired") {
        return "این درخواست تایید منقضی شده است و اجرا در وضعیت نیازمند بررسی قرار گرفت.";
      }
      return `تضاد نسخه یا وضعیت (${error.message}). اطلاعات با سرور همگام‌سازی شد؛ لطفاً دوباره بررسی کنید.`;
    }
    if (error.status === 403) {
      return "شما مجوز لازم برای انجام این عملیات را ندارید.";
    }
    if (error.status === 404) {
      return "مورد درخواستی یافت نشد یا ماژول گردش‌کار در سرور غیرفعال است.";
    }
    return error.message || fallback;
  }
  if (error instanceof Error && error.message) {
    return error.message;
  }
  return fallback;
}

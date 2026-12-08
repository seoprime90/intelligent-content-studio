import type { StatusTone } from "@/config/lifecycle";
import {
  IcpeApiError,
  type MediaAssetStatus,
  type WordPressMediaJobStatus,
  type WordPressMediaSyncStatus,
} from "@/lib/api/icpeClient";
import { faNumber } from "@/lib/format";

export const MEDIA_MAX_UPLOAD_BYTES = 10 * 1024 * 1024;
export const MEDIA_ALLOWED_MIME_TYPES: ReadonlySet<string> = new Set([
  "image/jpeg",
  "image/png",
  "image/webp",
]);

export const MEDIA_CATEGORIES: ReadonlyArray<{ value: string; label: string }> = [
  { value: "general", label: "عمومی" },
  { value: "featured", label: "تصویر شاخص" },
  { value: "inline", label: "داخل مقاله" },
  { value: "diagram", label: "نمودار و اینفوگرافیک" },
  { value: "product", label: "محصول" },
];

export const MEDIA_STATUS_META: Record<MediaAssetStatus, { label: string; tone: StatusTone }> = {
  uploading: { label: "در حال بارگذاری", tone: "neutral" },
  processing: { label: "در حال پردازش", tone: "warning" },
  ready: { label: "آماده", tone: "success" },
  failed: { label: "ناموفق", tone: "danger" },
  archived: { label: "بایگانی‌شده", tone: "neutral" },
  deleting: { label: "در حال حذف", tone: "warning" },
};

export const WP_MEDIA_SYNC_STATUS_META: Record<
  WordPressMediaSyncStatus,
  { label: string; tone: StatusTone }
> = {
  pending: { label: "در صف ارسال", tone: "neutral" },
  uploading: { label: "در حال ارسال به وردپرس", tone: "warning" },
  synced: { label: "همگام‌سازی شده", tone: "success" },
  requires_attention: { label: "نیازمند بررسی دستی", tone: "danger" },
  failed: { label: "خطا در ارسال", tone: "danger" },
};

export const WP_MEDIA_JOB_STATUS_META: Record<
  WordPressMediaJobStatus,
  { label: string; tone: StatusTone }
> = {
  queued: { label: "در صف", tone: "neutral" },
  running: { label: "در حال اجرا", tone: "warning" },
  completed: { label: "تکمیل‌شده", tone: "success" },
  requires_attention: { label: "نیازمند بررسی دستی", tone: "danger" },
  failed: { label: "ناموفق", tone: "danger" },
  cancelled: { label: "لغوشده", tone: "neutral" },
};

export const USAGE_COUNT_LABEL = "ارجاعات محافظت‌شده در مقالات";

export function formatBytesFa(bytes: number): string {
  if (!Number.isFinite(bytes) || bytes <= 0) return "۰ بایت";
  if (bytes < 1024) return `${faNumber(bytes)} بایت`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${faNumber(Math.round(kb))} کیلوبایت`;
  const mb = kb / 1024;
  return `${mb.toFixed(1).replace(".", "٫")} مگابایت`;
}

export function formatMediaError(err: unknown): string {
  if (err instanceof IcpeApiError) {
    if (err.status === 413) {
      return "حجم فایل از حد مجاز (۱۰ مگابایت) بیشتر است یا سهمیه فضای ذخیره‌سازی پر شده است.";
    }
    if (err.status === 409) {
      if (err.message.toLowerCase().includes("quota")) {
        return "تعداد تصاویر فعال به سقف مجاز (۵۰۰ فایل) رسیده است.";
      }
      return err.message;
    }
    if (err.status === 422) {
      if (err.code === "unsupported_format") {
        return "فرمت فایل مجاز نیست؛ فقط JPEG، PNG و WebP پشتیبانی می‌شوند (SVG و GIF مجاز نیستند).";
      }
      if (err.code === "image_too_large_pixels") {
        return "ابعاد تصویر از سقف مجاز (۲۵ مگاپیکسل) بیشتر است.";
      }
      if (err.code === "corrupted_image") {
        return "فایل تصویر معتبر نیست یا آسیب دیده است.";
      }
    }
    return err.message;
  }
  if (err instanceof Error) return err.message;
  return "خطای غیرمنتظره در عملیات رسانه رخ داد.";
}

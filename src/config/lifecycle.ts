import type { LifecycleStage } from "@/types/domain";

export type StatusTone = "neutral" | "info" | "warning" | "success" | "primary" | "danger";

export const LIFECYCLE: Record<LifecycleStage, { label: string; tone: StatusTone; chart: string }> =
  {
    keyword_planning: { label: "برنامه‌ریزی کلمات", tone: "neutral", chart: "bg-chart-6" },
    drafting: { label: "در حال نگارش", tone: "info", chart: "bg-chart-4" },
    assembly: { label: "ترکیب محتوا و تصویر", tone: "primary", chart: "bg-chart-1" },
    seo_prep: { label: "آماده‌سازی سئو", tone: "warning", chart: "bg-chart-3" },
    review: { label: "در انتظار بازبینی", tone: "danger", chart: "bg-chart-5" },
    ready: { label: "آماده انتشار", tone: "success", chart: "bg-chart-2" },
    published: { label: "منتشرشده", tone: "success", chart: "bg-success" },
  };

export const LIFECYCLE_ORDER: LifecycleStage[] = [
  "keyword_planning",
  "drafting",
  "assembly",
  "seo_prep",
  "review",
  "ready",
  "published",
];

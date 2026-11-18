/** Static catalogue of planned external services. Nothing here is connected. */
import type { ExternalService } from "@/types/domain";

export const EXTERNAL_SERVICES: ExternalService[] = [
  {
    id: "fastapi",
    name: "ICPE API (FastAPI)",
    description: "بک‌اند اصلی، منطق کسب‌وکار و احراز هویت",
    category: "backend",
    status: "not_connected",
  },
  {
    id: "postgres",
    name: "PostgreSQL",
    description: "پایگاه داده چندمستأجری",
    category: "infra",
    status: "not_connected",
  },
  {
    id: "wordpress",
    name: "WordPress",
    description: "مقصد انتشار محتوا",
    category: "cms",
    status: "planned",
  },
  {
    id: "rankmath",
    name: "Rank Math",
    description: "متادیتا و تنظیمات سئو وردپرس",
    category: "seo",
    status: "planned",
  },
  {
    id: "gsc",
    name: "Google Search Console",
    description: "داده‌های عملکرد جستجو",
    category: "seo",
    status: "planned",
  },
  {
    id: "minio",
    name: "MinIO",
    description: "ذخیره‌سازی تصاویر و فایل‌ها",
    category: "storage",
    status: "planned",
  },
  { id: "redis", name: "Redis", description: "صف و کش", category: "infra", status: "planned" },
  {
    id: "langgraph",
    name: "LangGraph",
    description: "ارکستراسیون عامل‌های تولید محتوا",
    category: "ai",
    status: "planned",
  },
  {
    id: "9router",
    name: "9Router",
    description: "درگاه مدل‌های زبانی",
    category: "ai",
    status: "planned",
  },
  {
    id: "n8n",
    name: "n8n",
    description: "اتوماسیون گردش‌کار",
    category: "automation",
    status: "planned",
  },
];

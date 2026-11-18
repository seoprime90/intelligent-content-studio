import { createFileRoute } from "@tanstack/react-router";
import { SitesPage } from "@/features/keywords/SitesPage";

const title = "مدیریت سایت‌ها | ICPE";
const description = "افزودن، ویرایش و فعال‌سازی سایت‌های هوشمندی کلمات کلیدی (نمایشی).";

export const Route = createFileRoute("/keywords/sites")({
  head: () => ({
    meta: [
      { title },
      { name: "description", content: description },
      { property: "og:title", content: title },
      { property: "og:description", content: description },
      { property: "og:type", content: "website" },
      { name: "twitter:card", content: "summary" },
    ],
  }),
  component: SitesPage,
});

import { createFileRoute } from "@tanstack/react-router";
import { ClustersPage } from "@/features/keywords/ki/ClustersPage";

const title = "خوشه‌بندی موضوعی | ICPE";
const description = "خوشه‌های موضوعی کلمات کلیدی با ادغام، جداسازی و تاریخچه نسخه (نمایشی).";

export const Route = createFileRoute("/keywords/clusters")({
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
  component: ClustersPage,
});

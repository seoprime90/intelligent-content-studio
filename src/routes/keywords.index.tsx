import { createFileRoute } from "@tanstack/react-router";
import { KeywordDashboard } from "@/features/keywords/KeywordDashboard";

const title = "داشبورد هوشمندی کلمات کلیدی | ICPE";
const description = "وضعیت سایت فعال، روند جستجو، فرصت‌های محتوایی و فعالیت‌های اخیر.";

export const Route = createFileRoute("/keywords/")({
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
  component: KeywordDashboard,
});

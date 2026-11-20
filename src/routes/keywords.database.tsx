import { createFileRoute } from "@tanstack/react-router";
import { KeywordDatabasePage } from "@/features/keywords/ki/KeywordDatabasePage";

const title = "پایگاه کلمات کلیدی | ICPE";
const description = "کلمات کلیدی سایت فعال با معیارهای Search Console، هدف و خوشه (نمایشی).";

export const Route = createFileRoute("/keywords/database")({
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
  component: KeywordDatabasePage,
});

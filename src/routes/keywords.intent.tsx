import { createFileRoute } from "@tanstack/react-router";
import { IntentPage } from "@/features/keywords/ki/IntentPage";

const title = "هدف جستجو | ICPE";
const description = "بررسی، تأیید و اصلاح طبقه‌بندی هدف جستجو برای سایت فعال (نمایشی).";

export const Route = createFileRoute("/keywords/intent")({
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
  component: IntentPage,
});

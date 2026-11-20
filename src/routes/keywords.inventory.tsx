import { createFileRoute } from "@tanstack/react-router";
import { InventoryPage } from "@/features/keywords/ki/InventoryPage";

const title = "فهرست محتوا | ICPE";
const description =
  "فهرست برگه‌ها و نوشته‌های سایت فعال با فیلتر، مرتب‌سازی و انتخاب دامنه (نمایشی).";

export const Route = createFileRoute("/keywords/inventory")({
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
  component: InventoryPage,
});

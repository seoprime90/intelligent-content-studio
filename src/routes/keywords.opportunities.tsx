import { createFileRoute } from "@tanstack/react-router";
import { OpportunitiesPage } from "@/features/keywords/ki/OpportunitiesPage";

const title = "نگاشت و فرصت‌های سئو | ICPE";
const description =
  "نگاشت چندبه‌چند کلمات کلیدی به صفحات، تشخیص هم‌پوشانی، شکاف محتوا و تاریخچه همگام‌سازی.";

export const Route = createFileRoute("/keywords/opportunities")({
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
  component: OpportunitiesPage,
});

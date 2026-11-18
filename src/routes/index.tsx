import { createFileRoute } from "@tanstack/react-router";
import { OverviewPage } from "@/features/overview/OverviewPage";

export const Route = createFileRoute("/")({
  head: () => ({
    meta: [
      { title: "نمای کلی | ICPE" },
      {
        name: "description",
        content: "داشبورد عملیات محتوای ICPE: وضعیت پروژه‌ها، چرخه عمر محتوا و سرویس‌ها.",
      },
      { property: "og:title", content: "نمای کلی | ICPE" },
      { property: "og:description", content: "داشبورد عملیات محتوای ICPE." },
    ],
  }),
  component: OverviewPage,
});

import { createFileRoute } from "@tanstack/react-router";
import { ReportsPage } from "@/features/reports/ReportsPage";

export const Route = createFileRoute("/reports")({
  head: () => ({
    meta: [
      { title: "گزارش‌ها | ICPE" },
      { name: "description", content: "گزارش عملکرد تولید و جستجو." },
      { property: "og:title", content: "گزارش‌ها | ICPE" },
      { property: "og:description", content: "گزارش عملکرد تولید و جستجو." },
    ],
  }),
  component: ReportsPage,
});

import { createFileRoute } from "@tanstack/react-router";
import { BarChart3 } from "lucide-react";
import { PlaceholderPage } from "@/components/common/PlaceholderPage";

export const Route = createFileRoute("/reports")({
  head: () => ({
    meta: [
      { title: "گزارش‌ها | ICPE" },
      { name: "description", content: "گزارش عملکرد تولید و جستجو." },
      { property: "og:title", content: "گزارش‌ها | ICPE" },
      { property: "og:description", content: "گزارش عملکرد تولید و جستجو." },
    ],
  }),
  component: Page,
});

function Page() {
  return (
    <PlaceholderPage
      title="گزارش‌ها"
      description="گزارش عملکرد تولید و جستجو."
      icon={BarChart3}
      capabilities={["گزارش بهره\u200cوری تیم", "عملکرد جستجو", "خروجی گزارش"]}
      dependsOn={["ICPE API", "Google Search Console"]}
    />
  );
}

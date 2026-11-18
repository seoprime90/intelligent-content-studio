import { createFileRoute } from "@tanstack/react-router";
import { Search } from "lucide-react";
import { PlaceholderPage } from "@/components/common/PlaceholderPage";

export const Route = createFileRoute("/keywords")({
  head: () => ({
    meta: [
      { title: "هوشمندی کلمات کلیدی | ICPE" },
      { name: "description", content: "تحقیق، خوشه‌بندی و برنامه‌ریزی کلمات کلیدی فارسی." },
      { property: "og:title", content: "هوشمندی کلمات کلیدی | ICPE" },
      { property: "og:description", content: "تحقیق، خوشه‌بندی و برنامه‌ریزی کلمات کلیدی فارسی." },
    ],
  }),
  component: Page,
});

function Page() {
  return (
    <PlaceholderPage
      title="هوشمندی کلمات کلیدی"
      description="تحقیق، خوشه‌بندی و برنامه‌ریزی کلمات کلیدی فارسی."
      icon={Search}
      capabilities={[
        "تحقیق و خوشه\u200cبندی کلمات کلیدی",
        "تحلیل نیت جستجو",
        "تقویم محتوایی بر اساس خوشه\u200cها",
      ]}
      dependsOn={["ICPE API", "Google Search Console"]}
    />
  );
}

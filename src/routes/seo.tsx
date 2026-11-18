import { createFileRoute } from "@tanstack/react-router";
import { SearchCheck } from "lucide-react";
import { PlaceholderPage } from "@/components/common/PlaceholderPage";

export const Route = createFileRoute("/seo")({
  head: () => ({
    meta: [
      { title: "سئو و آماده‌سازی انتشار | ICPE" },
      { name: "description", content: "متادیتا، لینک‌سازی داخلی و چک‌لیست انتشار." },
      { property: "og:title", content: "سئو و آماده‌سازی انتشار | ICPE" },
      { property: "og:description", content: "متادیتا، لینک‌سازی داخلی و چک‌لیست انتشار." },
    ],
  }),
  component: Page,
});

function Page() {
  return (
    <PlaceholderPage
      title="سئو و آماده‌سازی انتشار"
      description="متادیتا، لینک‌سازی داخلی و چک‌لیست انتشار."
      icon={SearchCheck}
      capabilities={["متادیتای Rank Math", "پیشنهاد لینک داخلی", "چک\u200cلیست آمادگی انتشار"]}
      dependsOn={["ICPE API", "WordPress", "Rank Math"]}
    />
  );
}

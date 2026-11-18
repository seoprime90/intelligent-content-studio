import { createFileRoute } from "@tanstack/react-router";
import { Settings } from "lucide-react";
import { PlaceholderPage } from "@/components/common/PlaceholderPage";

export const Route = createFileRoute("/settings")({
  head: () => ({
    meta: [
      { title: "تنظیمات | ICPE" },
      { name: "description", content: "تنظیمات فضای کاری، کاربران و دسترسی‌ها." },
      { property: "og:title", content: "تنظیمات | ICPE" },
      { property: "og:description", content: "تنظیمات فضای کاری، کاربران و دسترسی‌ها." },
    ],
  }),
  component: Page,
});

function Page() {
  return (
    <PlaceholderPage
      title="تنظیمات"
      description="تنظیمات فضای کاری، کاربران و دسترسی‌ها."
      icon={Settings}
      capabilities={["پروفایل فضای کاری", "کاربران و نقش\u200cها", "زبان و قالب محتوا"]}
      dependsOn={["ICPE API (احراز هویت)"]}
    />
  );
}

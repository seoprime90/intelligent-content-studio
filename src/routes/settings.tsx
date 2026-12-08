import { createFileRoute } from "@tanstack/react-router";
import { SettingsPage } from "@/features/settings/SettingsPage";

export const Route = createFileRoute("/settings")({
  head: () => ({
    meta: [
      { title: "تنظیمات فضای کاری | ICPE" },
      { name: "description", content: "تنظیمات فضای کاری، کاربران، نقش‌ها و دعوت‌نامه‌ها." },
      { property: "og:title", content: "تنظیمات فضای کاری | ICPE" },
      { property: "og:description", content: "تنظیمات فضای کاری، کاربران و دسترسی‌ها." },
    ],
  }),
  component: SettingsPage,
});

import { createFileRoute } from "@tanstack/react-router";
import { PenLine } from "lucide-react";
import { PlaceholderPage } from "@/components/common/PlaceholderPage";

export const Route = createFileRoute("/production")({
  head: () => ({
    meta: [
      { title: "تولید محتوا | ICPE" },
      { name: "description", content: "نگارش و ویرایش مقالات با کمک هوش مصنوعی." },
      { property: "og:title", content: "تولید محتوا | ICPE" },
      { property: "og:description", content: "نگارش و ویرایش مقالات با کمک هوش مصنوعی." },
    ],
  }),
  component: Page,
});

function Page() {
  return (
    <PlaceholderPage
      title="تولید محتوا"
      description="نگارش و ویرایش مقالات با کمک هوش مصنوعی."
      icon={PenLine}
      capabilities={["تولید پیش\u200cنویس با عامل\u200cها", "ویرایشگر فارسی", "بازبینی و تأیید"]}
      dependsOn={["ICPE API", "LangGraph", "9Router"]}
    />
  );
}

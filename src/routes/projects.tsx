import { createFileRoute } from "@tanstack/react-router";
import { FolderKanban } from "lucide-react";
import { PlaceholderPage } from "@/components/common/PlaceholderPage";

export const Route = createFileRoute("/projects")({
  head: () => ({
    meta: [
      { title: "پروژه‌های محتوا | ICPE" },
      { name: "description", content: "مدیریت پروژه‌ها و خوشه‌های محتوایی." },
      { property: "og:title", content: "پروژه‌های محتوا | ICPE" },
      { property: "og:description", content: "مدیریت پروژه‌ها و خوشه‌های محتوایی." },
    ],
  }),
  component: Page,
});

function Page() {
  return (
    <PlaceholderPage
      title="پروژه‌های محتوا"
      description="مدیریت پروژه‌ها و خوشه‌های محتوایی."
      icon={FolderKanban}
      capabilities={["ایجاد و مدیریت پروژه", "تخصیص مسئول و مهلت", "پیگیری مراحل چرخه عمر"]}
      dependsOn={["ICPE API", "PostgreSQL"]}
    />
  );
}

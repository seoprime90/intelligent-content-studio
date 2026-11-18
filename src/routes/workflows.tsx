import { createFileRoute } from "@tanstack/react-router";
import { Workflow } from "lucide-react";
import { PlaceholderPage } from "@/components/common/PlaceholderPage";

export const Route = createFileRoute("/workflows")({
  head: () => ({
    meta: [
      { title: "گردش‌کارها | ICPE" },
      { name: "description", content: "تعریف و پایش گردش‌کارهای تولید محتوا." },
      { property: "og:title", content: "گردش‌کارها | ICPE" },
      { property: "og:description", content: "تعریف و پایش گردش‌کارهای تولید محتوا." },
    ],
  }),
  component: Page,
});

function Page() {
  return (
    <PlaceholderPage
      title="گردش‌کارها"
      description="تعریف و پایش گردش‌کارهای تولید محتوا."
      icon={Workflow}
      capabilities={["گردش\u200cکارهای چندمرحله\u200cای", "پایش اجرا", "اتوماسیون ترکیبی"]}
      dependsOn={["LangGraph", "n8n", "Redis"]}
    />
  );
}

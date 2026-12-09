import { createFileRoute } from "@tanstack/react-router";
import { WorkflowsPage } from "@/features/workflows/WorkflowsPage";

export const Route = createFileRoute("/workflows")({
  head: () => ({
    meta: [
      { title: "گردش‌کارها | ICPE" },
      { name: "description", content: "تعریف و پایش گردش‌کارهای تولید محتوا." },
      { property: "og:title", content: "گردش‌کارها | ICPE" },
      { property: "og:description", content: "تعریف و پایش گردش‌کارهای تولید محتوا." },
    ],
  }),
  component: WorkflowsPage,
});

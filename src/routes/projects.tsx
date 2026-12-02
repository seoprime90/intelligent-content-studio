import { createFileRoute } from "@tanstack/react-router";
import { SiteProvider } from "@/features/keywords/SiteContext";
import { ProjectsPage } from "@/features/projects/ProjectsPage";

export const Route = createFileRoute("/projects")({
  validateSearch: (search: Record<string, unknown>): { projectId?: string } =>
    typeof search["projectId"] === "string" ? { projectId: search["projectId"] } : {},
  head: () => ({
    meta: [
      { title: "پروژه‌های محتوا | ICPE" },
      { name: "description", content: "مدیریت پروژه‌ها و بریف‌های محتوایی." },
      { property: "og:title", content: "پروژه‌های محتوا | ICPE" },
      { property: "og:description", content: "مدیریت پروژه‌ها و بریف‌های محتوایی." },
    ],
  }),
  component: Page,
});

function Page() {
  const { projectId } = Route.useSearch();
  return (
    <SiteProvider>
      <ProjectsPage initialProjectId={projectId} />
    </SiteProvider>
  );
}

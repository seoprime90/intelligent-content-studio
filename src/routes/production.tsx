import { createFileRoute } from "@tanstack/react-router";
import { SiteProvider } from "@/features/keywords/SiteContext";
import { ProductionPage } from "@/features/production/ProductionPage";

export const Route = createFileRoute("/production")({
  validateSearch: (search: Record<string, unknown>): { projectId?: string } =>
    typeof search["projectId"] === "string" ? { projectId: search["projectId"] } : {},
  head: () => ({
    meta: [
      { title: "تولید محتوا | ICPE" },
      { name: "description", content: "تولید و ویرایش مقالات ساختاریافته از بریف تأییدشده." },
      { property: "og:title", content: "تولید محتوا | ICPE" },
      {
        property: "og:description",
        content: "تولید و ویرایش مقالات ساختاریافته از بریف تأییدشده.",
      },
    ],
  }),
  component: Page,
});

function Page() {
  const { projectId } = Route.useSearch();
  return (
    <SiteProvider>
      <ProductionPage initialProjectId={projectId} />
    </SiteProvider>
  );
}

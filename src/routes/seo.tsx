import { createFileRoute } from "@tanstack/react-router";
import { SiteProvider } from "@/features/keywords/SiteContext";
import { SeoEnrichmentPage } from "@/features/seo/SeoEnrichmentPage";

export const Route = createFileRoute("/seo")({
  validateSearch: (
    search: Record<string, unknown>,
  ): { projectId?: string; articleId?: string } => ({
    ...(typeof search["projectId"] === "string" ? { projectId: search["projectId"] } : {}),
    ...(typeof search["articleId"] === "string" ? { articleId: search["articleId"] } : {}),
  }),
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
  const { projectId, articleId } = Route.useSearch();
  return (
    <SiteProvider>
      <SeoEnrichmentPage initialProjectId={projectId} initialArticleId={articleId} />
    </SiteProvider>
  );
}

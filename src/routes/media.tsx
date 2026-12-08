import { createFileRoute } from "@tanstack/react-router";
import { SiteProvider } from "@/features/keywords/SiteContext";
import { MediaLibraryPage } from "@/features/media/MediaLibraryPage";

export const Route = createFileRoute("/media")({
  head: () => ({
    meta: [
      { title: "رسانه و تصاویر | ICPE" },
      { name: "description", content: "کتابخانه تصاویر و ترکیب محتوا با رسانه." },
      { property: "og:title", content: "رسانه و تصاویر | ICPE" },
      { property: "og:description", content: "کتابخانه تصاویر و ترکیب محتوا با رسانه." },
    ],
  }),
  component: Page,
});

function Page() {
  return (
    <SiteProvider>
      <MediaLibraryPage />
    </SiteProvider>
  );
}

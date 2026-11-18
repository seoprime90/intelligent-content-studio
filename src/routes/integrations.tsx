import { createFileRoute } from "@tanstack/react-router";
import { PageHeader } from "@/components/common/PageHeader";
import { ServicesPanel } from "@/features/overview/ServicesPanel";
import { EXTERNAL_SERVICES } from "@/mocks/services";

export const Route = createFileRoute("/integrations")({
  head: () => ({
    meta: [
      { title: "اتصال‌ها | ICPE" },
      {
        name: "description",
        content: "فهرست سرویس‌های خارجی برنامه‌ریزی‌شده برای ICPE. هیچ‌کدام هنوز متصل نیستند.",
      },
      { property: "og:title", content: "اتصال‌ها | ICPE" },
      { property: "og:description", content: "سرویس‌های خارجی برنامه‌ریزی‌شده ICPE." },
    ],
  }),
  component: Page,
});

function Page() {
  return (
    <>
      <PageHeader
        title="اتصال‌ها"
        description="سرویس‌های خارجی که در فازهای بعدی از طریق بک‌اند FastAPI متصل می‌شوند. اتصال مستقیم از مرورگر انجام نمی‌شود و هیچ کلید یا اعتبارنامه‌ای در این برنامه ذخیره نمی‌شود."
      />
      <ServicesPanel services={EXTERNAL_SERVICES} />
    </>
  );
}

import { createFileRoute } from "@tanstack/react-router";
import { PageHeader } from "@/components/common/PageHeader";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { AiProvidersPanel } from "@/features/ai-providers/AiProvidersPage";
import { ServicesPanel } from "@/features/overview/ServicesPanel";
import { EXTERNAL_SERVICES } from "@/mocks/services";

export const Route = createFileRoute("/integrations")({
  head: () => ({
    meta: [
      { title: "اتصال‌ها و ارائه‌دهندگان هوش مصنوعی | ICPE" },
      {
        name: "description",
        content: "مدیریت ارائه‌دهندگان هوش مصنوعی، مدل‌ها، مسیریابی وظایف و سرویس‌های خارجی ICPE.",
      },
      { property: "og:title", content: "اتصال‌ها | ICPE" },
      { property: "og:description", content: "ارائه‌دهندگان هوش مصنوعی و سرویس‌های خارجی ICPE." },
    ],
  }),
  component: Page,
});

function Page() {
  return (
    <>
      <PageHeader
        title="اتصال‌ها و ارائه‌دهندگان هوش مصنوعی"
        description="مدیریت چند-ارائه‌دهنده‌ای AI (Jev، 9Router، OpenAI)، قوانین مسیریابی و وضعیت سرویس‌های پلتفرم. همه اعتبارنامه‌ها به‌صورت رمزنگاری‌شده در سرور نگهداری می‌شوند."
      />
      <Tabs defaultValue="ai" dir="rtl" className="space-y-6">
        <TabsList>
          <TabsTrigger value="ai">ارائه‌دهندگان و مدل‌های AI</TabsTrigger>
          <TabsTrigger value="platform">سرویس‌های پلتفرم</TabsTrigger>
        </TabsList>
        <TabsContent value="ai">
          <AiProvidersPanel />
        </TabsContent>
        <TabsContent value="platform">
          <ServicesPanel services={EXTERNAL_SERVICES} />
        </TabsContent>
      </Tabs>
    </>
  );
}

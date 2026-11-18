import { createFileRoute } from "@tanstack/react-router";
import { Images } from "lucide-react";
import { PlaceholderPage } from "@/components/common/PlaceholderPage";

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
    <PlaceholderPage
      title="رسانه و تصاویر"
      description="کتابخانه تصاویر و ترکیب محتوا با رسانه."
      icon={Images}
      capabilities={["بارگذاری و مدیریت تصاویر", "متن جایگزین فارسی", "پیوست تصاویر به مقالات"]}
      dependsOn={["ICPE API", "MinIO"]}
    />
  );
}

import { RefreshCw, ServerCrash } from "lucide-react";
import { SectionCard } from "@/components/common/SectionCard";
import { Button } from "@/components/ui/button";

interface ServiceUnavailablePageProps {
  onRetry: () => void;
}

export function ServiceUnavailablePage({ onRetry }: ServiceUnavailablePageProps) {
  return (
    <div className="mx-auto flex min-h-[70vh] max-w-md items-center justify-center p-4" dir="rtl">
      <SectionCard
        className="w-full"
        title="سرویس احراز هویت در دسترس نیست"
        description="ارتباط با سرور احراز هویت برقرار نشد. لطفاً از فعال بودن سرویس مطمئن شوید و دوباره تلاش کنید."
        actions={<ServerCrash className="size-5 text-destructive" aria-hidden />}
      >
        <div className="space-y-4">
          <p className="text-sm text-muted-foreground">
            به دلایل امنیتی، دسترسی به فضای کاری بدون تایید نشست امکان‌پذیر نیست.
          </p>
          <Button type="button" onClick={onRetry} className="w-full">
            <RefreshCw className="size-4" aria-hidden />
            تلاش مجدد
          </Button>
        </div>
      </SectionCard>
    </div>
  );
}

import { Link } from "@tanstack/react-router";
import { Info, ShieldAlert } from "lucide-react";
import { DemoBadge } from "@/components/common/DemoBadge";
import { PageHeader } from "@/components/common/PageHeader";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs";
import { isDemoModeAllowed, shouldUseDemoMode } from "@/features/auth/demoPolicy";
import { useAuth } from "@/features/auth/useAuth";
import { canAccessNavItem } from "@/config/navigation";
import type { TenantRole } from "@/types/settings";
import { InvitationsSection } from "./InvitationsSection";
import { TeamMembersSection } from "./TeamMembersSection";
import { WorkspaceProfileSection } from "./WorkspaceProfileSection";

export function SettingsPage() {
  const auth = useAuth();
  const useDemoMode = shouldUseDemoMode(auth.status, isDemoModeAllowed());
  const activeRole = auth.activeTenant?.role as TenantRole | undefined;
  const hasAdminAccess = canAccessNavItem({ allowedRoles: ["owner", "admin"] }, activeRole);

  if (auth.status === "loading") {
    return (
      <SectionCard title="در حال بررسی وضعیت نشست" description="لطفاً چند لحظه صبر کنید...">
        <p className="text-sm leading-7 text-muted-foreground">
          در حال بررسی وضعیت احراز هویت فضای کاری...
        </p>
      </SectionCard>
    );
  }

  if (auth.status === "service_unavailable") {
    return (
      <SectionCard
        title="سرویس احراز هویت در دسترس نیست"
        description="برقراری ارتباط با سرویس احراز هویت با خطا مواجه شد."
      >
        <p className="text-sm leading-7 text-destructive">
          سرویس احراز هویت در حال حاضر در دسترس نیست. لطفاً اتصال بک‌اند را بررسی کنید.
        </p>
      </SectionCard>
    );
  }

  if (useDemoMode) {
    return (
      <>
        <PageHeader
          title="تنظیمات فضای کاری"
          description="مدیریت نمایه، پیش‌فرض‌های تولید محتوا، اعضا و دعوت‌نامه‌ها."
          meta={<DemoBadge />}
        />
        <SectionCard
          title="حالت نمایشی فعال است"
          description="مدیریت فضای کاری و تیم نیازمند احراز هویت زنده است."
        >
          <div className="flex items-start gap-2 text-sm text-muted-foreground">
            <Info className="mt-0.5 size-4 shrink-0" aria-hidden />
            <p className="leading-7">
              در حالت نمایشی، مقادیر سهمیه یا اعضای تیم ساخته نمی‌شوند. برای مدیریت تنظیمات فضای
              کاری، با حساب مالک یا مدیر وارد شوید.
            </p>
          </div>
        </SectionCard>
      </>
    );
  }

  if (!hasAdminAccess || !activeRole) {
    return (
      <div className="mx-auto flex min-h-[50vh] max-w-md items-center justify-center p-4" dir="rtl">
        <SectionCard
          className="w-full"
          title="دسترسی غیرمجاز"
          description="فقط مالک یا مدیر فضای کاری مجاز به مشاهده و تغییر تنظیمات فضای کاری است."
          actions={<ShieldAlert className="size-5 text-destructive" aria-hidden />}
        >
          <Button asChild className="w-full">
            <Link to="/">بازگشت به نمای کلی</Link>
          </Button>
        </SectionCard>
      </div>
    );
  }

  return (
    <>
      <PageHeader
        title="تنظیمات فضای کاری"
        description="پیکربندی نمایه فضای کاری، پیش‌فرض‌های محتوا، سهمیه رسانه و مدیریت اعضا و دعوت‌نامه‌ها."
        meta={
          <StatusBadge tone="info">
            {activeRole === "owner" ? "دسترسی مالک" : "دسترسی مدیر"}
          </StatusBadge>
        }
      />

      <Tabs defaultValue="profile" dir="rtl" className="space-y-6">
        <TabsList>
          <TabsTrigger value="profile">نمایه و پیش‌فرض‌ها</TabsTrigger>
          <TabsTrigger value="members">اعضا و نقش‌ها</TabsTrigger>
          <TabsTrigger value="invitations">دعوت‌نامه‌ها</TabsTrigger>
        </TabsList>

        <TabsContent value="profile">
          <WorkspaceProfileSection />
        </TabsContent>

        <TabsContent value="members">
          <TeamMembersSection currentUserRole={activeRole} />
        </TabsContent>

        <TabsContent value="invitations">
          <InvitationsSection currentUserRole={activeRole} />
        </TabsContent>
      </Tabs>
    </>
  );
}

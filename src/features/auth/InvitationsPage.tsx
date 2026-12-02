import { useCallback, useEffect, useState } from "react";
import { CheckCircle2, MailOpen } from "lucide-react";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import { Button } from "@/components/ui/button";
import { useAuth } from "@/features/auth/useAuth";
import { IcpeApiError, icpeClient, type PendingInvitationDto } from "@/lib/api/icpeClient";
import { faDate } from "@/lib/format";

export function InvitationsPage() {
  const auth = useAuth();
  const [invitations, setInvitations] = useState<PendingInvitationDto[]>([]);
  const [loading, setLoading] = useState(true);
  const [acceptingId, setAcceptingId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [acceptedTenantName, setAcceptedTenantName] = useState<string | null>(null);

  const loadInvitations = useCallback(async () => {
    if (auth.status !== "authenticated" || auth.mustChangePassword) {
      setLoading(false);
      return;
    }
    setLoading(true);
    setError(null);
    try {
      const rows = await icpeClient.listPendingInvitations();
      setInvitations(rows);
    } catch (err) {
      setError(err instanceof IcpeApiError ? err.message : "خطا در دریافت دعوت‌نامه‌ها.");
    } finally {
      setLoading(false);
    }
  }, [auth.status, auth.mustChangePassword]);

  useEffect(() => {
    void loadInvitations();
  }, [loadInvitations]);

  const handleAccept = async (inv: PendingInvitationDto) => {
    setAcceptingId(inv.id);
    setError(null);
    try {
      const res = await icpeClient.acceptExistingInvitation(inv.id);
      setInvitations((prev) => prev.filter((item) => item.id !== inv.id));
      setAcceptedTenantName(res.tenant_name);
    } catch (err) {
      setError(err instanceof IcpeApiError ? err.message : "پذیرش دعوت‌نامه ناموفق بود.");
    } finally {
      setAcceptingId(null);
    }
  };

  return (
    <div className="mx-auto max-w-3xl space-y-4 p-4" dir="rtl">
      <SectionCard
        title="دعوت‌نامه‌های در انتظار"
        description="دعوت‌نامه‌های ارسال‌شده برای پیوستن به فضاهای کاری دیگر را مدیریت کنید."
        actions={<MailOpen className="size-5 text-primary" aria-hidden />}
      >
        <div className="space-y-3">
          {acceptedTenantName && (
            <div
              role="status"
              className="flex items-center gap-2 rounded-md border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-900"
            >
              <CheckCircle2 className="size-4 shrink-0" aria-hidden />
              <span>عضویت شما در فضای کاری «{acceptedTenantName}» فعال شد.</span>
            </div>
          )}

          {error && (
            <div
              role="alert"
              className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive"
            >
              {error}
            </div>
          )}

          {loading ? (
            <p className="text-sm text-muted-foreground">در حال بارگذاری دعوت‌نامه‌ها...</p>
          ) : invitations.length === 0 ? (
            <p className="text-sm text-muted-foreground">دعوت‌نامه در انتظاری وجود ندارد.</p>
          ) : (
            <ul className="space-y-2">
              {invitations.map((inv) => (
                <li
                  key={inv.id}
                  className="flex flex-wrap items-center justify-between gap-3 rounded-lg border p-3"
                >
                  <div className="space-y-1">
                    <div className="flex items-center gap-2">
                      <span className="font-medium">{inv.tenant_name}</span>
                      <StatusBadge tone="info">{inv.role}</StatusBadge>
                    </div>
                    <p className="text-xs text-muted-foreground">انقضا: {faDate(inv.expires_at)}</p>
                  </div>
                  <Button
                    size="sm"
                    disabled={acceptingId === inv.id}
                    onClick={() => void handleAccept(inv)}
                  >
                    {acceptingId === inv.id ? "در حال پذیرش..." : "پذیرش دعوت‌نامه"}
                  </Button>
                </li>
              ))}
            </ul>
          )}
        </div>
      </SectionCard>
    </div>
  );
}

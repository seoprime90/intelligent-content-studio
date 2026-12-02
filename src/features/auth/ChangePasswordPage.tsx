import { useState, type FormEvent } from "react";
import { ShieldAlert, ShieldCheck } from "lucide-react";
import { SectionCard } from "@/components/common/SectionCard";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAuth } from "@/features/auth/useAuth";
import { IcpeApiError } from "@/lib/api/icpeClient";

const MIN_PASSWORD_LENGTH = 12;

interface ChangePasswordPageProps {
  onNavigate?: ((to: string) => void) | undefined;
}

export function ChangePasswordPage({ onNavigate }: ChangePasswordPageProps) {
  const auth = useAuth();
  const [currentPassword, setCurrentPassword] = useState("");
  const [newPassword, setNewPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);

    if (newPassword.length < MIN_PASSWORD_LENGTH) {
      setError(`رمز عبور جدید باید حداقل ${MIN_PASSWORD_LENGTH} کاراکتر باشد.`);
      return;
    }
    if (newPassword !== confirmPassword) {
      setError("رمز عبور جدید و تکرار آن یکسان نیستند.");
      return;
    }
    if (newPassword === currentPassword) {
      setError("رمز عبور جدید باید با رمز عبور فعلی متفاوت باشد.");
      return;
    }

    setSubmitting(true);
    try {
      await auth.changePassword({
        current_password: currentPassword,
        new_password: newPassword,
      });
      onNavigate?.("/login?reason=password_changed");
    } catch (err) {
      if (err instanceof IcpeApiError) {
        setError(err.message);
      } else {
        setError("تغییر رمز عبور ناموفق بود.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="mx-auto flex min-h-[70vh] max-w-md items-center justify-center p-4" dir="rtl">
      <SectionCard
        className="w-full"
        title="تغییر رمز عبور"
        description="پس از تغییر رمز عبور، تمام نشست‌های فعال بسته شده و باید دوباره وارد شوید."
        actions={<ShieldCheck className="size-5 text-primary" aria-hidden />}
      >
        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
          {auth.mustChangePassword && (
            <div
              role="status"
              className="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900"
            >
              <ShieldAlert className="mt-0.5 size-4 shrink-0" aria-hidden />
              <span>تغییر رمز عبور موقت پیش از دسترسی به منابع فضای کاری الزامی است.</span>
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

          <div className="space-y-1.5">
            <Label htmlFor="cp-current">رمز عبور فعلی</Label>
            <Input
              id="cp-current"
              type="password"
              dir="ltr"
              autoComplete="current-password"
              required
              value={currentPassword}
              onChange={(e) => setCurrentPassword(e.target.value)}
            />
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="cp-new">رمز عبور جدید (حداقل ۱۲ کاراکتر)</Label>
            <Input
              id="cp-new"
              type="password"
              dir="ltr"
              autoComplete="new-password"
              required
              minLength={MIN_PASSWORD_LENGTH}
              value={newPassword}
              onChange={(e) => setNewPassword(e.target.value)}
            />
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="cp-confirm">تکرار رمز عبور جدید</Label>
            <Input
              id="cp-confirm"
              type="password"
              dir="ltr"
              autoComplete="new-password"
              required
              minLength={MIN_PASSWORD_LENGTH}
              value={confirmPassword}
              onChange={(e) => setConfirmPassword(e.target.value)}
            />
          </div>

          <Button type="submit" className="w-full" disabled={submitting}>
            {submitting ? "در حال ثبت..." : "ثبت رمز عبور جدید"}
          </Button>
        </form>
      </SectionCard>
    </div>
  );
}

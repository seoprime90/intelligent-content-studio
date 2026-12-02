import { useState, type FormEvent } from "react";
import { UserPlus } from "lucide-react";
import { SectionCard } from "@/components/common/SectionCard";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { IcpeApiError, icpeClient } from "@/lib/api/icpeClient";

const MIN_PASSWORD_LENGTH = 12;

interface AcceptInvitePageProps {
  initialToken?: string | undefined;
  onNavigate?: ((to: string) => void) | undefined;
}

export function AcceptInvitePage({ initialToken = "", onNavigate }: AcceptInvitePageProps) {
  const [token, setToken] = useState(initialToken);
  const [displayName, setDisplayName] = useState("");
  const [password, setPassword] = useState("");
  const [confirmPassword, setConfirmPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);

    if (!token.trim()) {
      setError("توکن دعوت‌نامه الزامی است.");
      return;
    }
    if (password.length < MIN_PASSWORD_LENGTH) {
      setError(`رمز عبور باید حداقل ${MIN_PASSWORD_LENGTH} کاراکتر باشد.`);
      return;
    }
    if (password !== confirmPassword) {
      setError("رمز عبور و تکرار آن یکسان نیستند.");
      return;
    }

    setSubmitting(true);
    try {
      await icpeClient.acceptInvitation({
        token: token.trim(),
        display_name: displayName.trim(),
        password,
      });
      onNavigate?.("/login?reason=invite_accepted");
    } catch (err) {
      if (err instanceof IcpeApiError) {
        setError(err.message);
      } else {
        setError("پذیرش دعوت‌نامه با خطا مواجه شد.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="mx-auto flex min-h-[70vh] max-w-md items-center justify-center p-4" dir="rtl">
      <SectionCard
        className="w-full"
        title="پذیرش دعوت‌نامه کاربر جدید"
        description="اطلاعات حساب خود را تکمیل کنید تا به فضای کاری دعوت‌شده بپیوندید."
        actions={<UserPlus className="size-5 text-primary" aria-hidden />}
      >
        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
          {error && (
            <div
              role="alert"
              className="rounded-md border border-destructive/40 bg-destructive/10 p-3 text-sm text-destructive"
            >
              {error}
            </div>
          )}

          {!initialToken && (
            <div className="space-y-1.5">
              <Label htmlFor="invite-token">توکن دعوت‌نامه</Label>
              <Input
                id="invite-token"
                type="text"
                dir="ltr"
                required
                value={token}
                onChange={(e) => setToken(e.target.value)}
              />
            </div>
          )}

          <div className="space-y-1.5">
            <Label htmlFor="invite-name">نام نمایشی</Label>
            <Input
              id="invite-name"
              type="text"
              required
              value={displayName}
              onChange={(e) => setDisplayName(e.target.value)}
              placeholder="نام و نام خانوادگی"
            />
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="invite-password">رمز عبور (حداقل ۱۲ کاراکتر)</Label>
            <Input
              id="invite-password"
              type="password"
              dir="ltr"
              autoComplete="new-password"
              required
              minLength={MIN_PASSWORD_LENGTH}
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="invite-confirm">تکرار رمز عبور</Label>
            <Input
              id="invite-confirm"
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
            {submitting ? "در حال ثبت..." : "ایجاد حساب و پذیرش دعوت"}
          </Button>
        </form>
      </SectionCard>
    </div>
  );
}

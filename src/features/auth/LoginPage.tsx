import { useState, type FormEvent } from "react";
import { KeyRound, LogIn } from "lucide-react";
import { SectionCard } from "@/components/common/SectionCard";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { useAuth } from "@/features/auth/useAuth";
import { IcpeApiError } from "@/lib/api/icpeClient";

export function sanitizeRedirectPath(raw: string | undefined): string {
  if (!raw || !raw.startsWith("/") || raw.startsWith("//")) {
    return "/";
  }
  return raw;
}

interface LoginPageProps {
  redirectTo?: string | undefined;
  reason?: string | undefined;
  onNavigate?: ((to: string) => void) | undefined;
}

export function LoginPage({ redirectTo, reason, onNavigate }: LoginPageProps) {
  const auth = useAuth();
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const infoMessage =
    reason === "password_changed"
      ? "رمز عبور با موفقیت تغییر یافت. لطفاً با رمز عبور جدید وارد شوید."
      : reason === "invite_accepted"
        ? "حساب کاربری شما فعال شد. اکنون می‌توانید وارد شوید."
        : null;

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    setError(null);
    setSubmitting(true);
    try {
      const res = await auth.login({ email: email.trim(), password });
      const target = res.user.must_change_password
        ? "/change-password"
        : sanitizeRedirectPath(redirectTo);
      onNavigate?.(target);
    } catch (err) {
      if (err instanceof IcpeApiError) {
        setError(err.message);
      } else {
        setError("خطا در برقراری ارتباط با سرور احراز هویت.");
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="mx-auto flex min-h-[70vh] max-w-md items-center justify-center p-4" dir="rtl">
      <SectionCard
        className="w-full"
        title="ورود به ICPE"
        description="برای دسترسی به فضای کاری، با ایمیل و رمز عبور خود وارد شوید."
        actions={<KeyRound className="size-5 text-primary" aria-hidden />}
      >
        <form onSubmit={(e) => void handleSubmit(e)} className="space-y-4">
          {infoMessage && (
            <div
              role="status"
              className="rounded-md border border-emerald-200 bg-emerald-50 p-3 text-sm text-emerald-900"
            >
              {infoMessage}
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
            <Label htmlFor="login-email">ایمیل</Label>
            <Input
              id="login-email"
              type="email"
              dir="ltr"
              autoComplete="email"
              required
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="name@company.com"
            />
          </div>

          <div className="space-y-1.5">
            <Label htmlFor="login-password">رمز عبور</Label>
            <Input
              id="login-password"
              type="password"
              dir="ltr"
              autoComplete="current-password"
              required
              value={password}
              onChange={(e) => setPassword(e.target.value)}
            />
          </div>

          <Button type="submit" className="w-full" disabled={submitting}>
            <LogIn className="size-4" aria-hidden />
            {submitting ? "در حال ورود..." : "ورود"}
          </Button>
        </form>
      </SectionCard>
    </div>
  );
}

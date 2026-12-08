import { useCallback, useEffect, useState, type FormEvent } from "react";
import {
  AlertCircle,
  Check,
  Copy,
  KeyRound,
  Loader2,
  Mail,
  MailPlus,
  RefreshCw,
  Trash2,
} from "lucide-react";
import { EmptyState } from "@/components/common/EmptyState";
import { SectionCard } from "@/components/common/SectionCard";
import { StatusBadge } from "@/components/common/StatusBadge";
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { IcpeApiError, icpeClient } from "@/lib/api/icpeClient";
import type { TenantInvitationDto, TenantRole } from "@/types/settings";

const ROLE_LABELS: Record<TenantRole, string> = {
  owner: "مالک (Owner)",
  admin: "مدیر (Admin)",
  editor: "ویرایشگر (Editor)",
  viewer: "بیننده (Viewer)",
};

const OWNER_INVITE_ROLES: TenantRole[] = ["owner", "admin", "editor", "viewer"];
const ADMIN_INVITE_ROLES: TenantRole[] = ["admin", "editor", "viewer"];

interface EphemeralInviteTokenState {
  email: string;
  token: string;
}

type PendingInviteAction =
  | { kind: "resend"; invitation: TenantInvitationDto }
  | { kind: "revoke"; invitation: TenantInvitationDto };

function formatInviteError(err: unknown): string {
  if (err instanceof IcpeApiError) {
    if (err.status === 403) {
      return "شما مجوز مدیریت این دعوت‌نامه را ندارید.";
    }
    if (err.status === 409) {
      return err.message || "دعوت‌نامه فعال یا عضویت تکراری برای این ایمیل وجود دارد.";
    }
    if (err.status === 429) {
      return "تعداد درخواست‌های ارسال دعوت‌نامه بیش از حد مجاز است. لطفاً کمی صبر کنید.";
    }
    return err.message;
  }
  return "خطا در ارتباط با سرور برای مدیریت دعوت‌نامه‌ها.";
}

function invitationStatusBadge(inv: TenantInvitationDto) {
  if (inv.accepted_at) {
    return <StatusBadge tone="success">پذیرفته‌شده</StatusBadge>;
  }
  if (new Date(inv.expires_at).getTime() <= Date.now()) {
    return <StatusBadge tone="danger">منقضی‌شده</StatusBadge>;
  }
  return <StatusBadge tone="info">در انتظار</StatusBadge>;
}

export function InvitationsSection({ currentUserRole }: { currentUserRole: TenantRole }) {
  const [invitations, setInvitations] = useState<TenantInvitationDto[]>([]);
  const [loading, setLoading] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [mutating, setMutating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [infoMessage, setInfoMessage] = useState<string | null>(null);

  const [email, setEmail] = useState("");
  const [role, setRole] = useState<TenantRole>("editor");
  // Ephemeral in-memory state only — never persisted to localStorage, sessionStorage, or caches.
  const [ephemeralToken, setEphemeralToken] = useState<EphemeralInviteTokenState | null>(null);
  const [copied, setCopied] = useState(false);
  const [pendingAction, setPendingAction] = useState<PendingInviteAction | null>(null);

  const isOwner = currentUserRole === "owner";
  const inviteRoles = isOwner ? OWNER_INVITE_ROLES : ADMIN_INVITE_ROLES;

  const loadInvitations = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const list = await icpeClient.listTenantInvitations();
      setInvitations(list);
    } catch (err) {
      setError(formatInviteError(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadInvitations();
    return () => {
      setEphemeralToken(null);
    };
  }, [loadInvitations]);

  async function handleCreate(event: FormEvent) {
    event.preventDefault();
    setError(null);
    setInfoMessage(null);
    setEphemeralToken(null);
    setCopied(false);

    const normalizedEmail = email.trim().toLowerCase();
    if (!normalizedEmail || !normalizedEmail.includes("@")) {
      setError("لطفاً یک نشانی ایمیل معتبر وارد کنید.");
      return;
    }

    setSubmitting(true);
    try {
      const res = await icpeClient.createTenantInvitation({
        email: normalizedEmail,
        role,
      });
      setEmail("");
      if (res.one_time_invite_token) {
        setEphemeralToken({
          email: res.invitation.email,
          token: res.one_time_invite_token,
        });
      } else {
        setInfoMessage(
          `دعوت‌نامه برای کاربر موجود (${res.invitation.email}) ثبت شد. توکن یک‌بارمصرف برای کاربران موجود صادر نمی‌شود.`,
        );
      }
      await loadInvitations();
    } catch (err) {
      setError(formatInviteError(err));
    } finally {
      setSubmitting(false);
    }
  }

  async function confirmAction() {
    if (!pendingAction) return;
    setMutating(true);
    setError(null);
    setInfoMessage(null);
    setEphemeralToken(null);
    setCopied(false);
    try {
      if (pendingAction.kind === "revoke") {
        await icpeClient.revokeTenantInvitation(pendingAction.invitation.id);
        setInfoMessage(`دعوت‌نامه ${pendingAction.invitation.email} لغو شد.`);
      } else {
        const res = await icpeClient.resendTenantInvitation(pendingAction.invitation.id);
        if (res.one_time_invite_token) {
          setEphemeralToken({
            email: res.invitation.email,
            token: res.one_time_invite_token,
          });
        } else {
          setInfoMessage(`دعوت‌نامه برای کاربر موجود (${res.invitation.email}) مجدداً ارسال شد.`);
        }
      }
      setPendingAction(null);
      await loadInvitations();
    } catch (err) {
      setError(formatInviteError(err));
      setPendingAction(null);
    } finally {
      setMutating(false);
    }
  }

  async function handleCopyToken() {
    if (!ephemeralToken) return;
    try {
      await navigator.clipboard.writeText(ephemeralToken.token);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  }

  return (
    <div className="space-y-6">
      <SectionCard
        title="ارسال دعوت‌نامه جدید"
        description="دعوت از همکاران با ایمیل و نقش مشخص. برای کاربران جدید، یک توکن یک‌بارمصرف فقط همین لحظه نمایش داده می‌شود."
      >
        <form onSubmit={(e) => void handleCreate(e)} className="grid gap-4 sm:grid-cols-3">
          <div className="space-y-2">
            <Label htmlFor="invite-email">ایمیل</Label>
            <Input
              id="invite-email"
              type="email"
              dir="ltr"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              placeholder="colleague@example.com"
              required
            />
          </div>
          <div className="space-y-2">
            <Label htmlFor="invite-role">نقش</Label>
            <select
              id="invite-role"
              value={role}
              onChange={(e) => setRole(e.target.value as TenantRole)}
              className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
            >
              {inviteRoles.map((r) => (
                <option key={r} value={r}>
                  {ROLE_LABELS[r]}
                </option>
              ))}
            </select>
          </div>
          <div className="flex items-end">
            <Button type="submit" className="w-full sm:w-auto" disabled={submitting}>
              {submitting ? (
                <>
                  <Loader2 className="me-2 size-4 animate-spin" aria-hidden />
                  در حال ارسال...
                </>
              ) : (
                <>
                  <MailPlus className="me-2 size-4" aria-hidden />
                  ارسال دعوت‌نامه
                </>
              )}
            </Button>
          </div>
        </form>

        {error ? (
          <div
            role="alert"
            className="mt-4 flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive"
          >
            <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden />
            <span>{error}</span>
          </div>
        ) : null}

        {infoMessage ? (
          <div
            role="status"
            className="mt-4 rounded-lg border border-emerald-500/30 bg-emerald-500/10 px-3 py-2 text-sm text-emerald-700"
          >
            {infoMessage}
          </div>
        ) : null}

        {ephemeralToken ? (
          <div
            role="status"
            data-testid="one-time-invite-token-banner"
            className="mt-4 space-y-2 rounded-lg border border-amber-500/40 bg-amber-500/10 p-4 text-sm"
          >
            <div className="flex items-center justify-between gap-2">
              <div className="flex items-center gap-2 font-semibold text-amber-900">
                <KeyRound className="size-4 shrink-0" aria-hidden />
                <span>توکن یک‌بارمصرف دعوت برای {ephemeralToken.email}</span>
              </div>
              <Button
                type="button"
                variant="ghost"
                size="sm"
                onClick={() => setEphemeralToken(null)}
              >
                بستن
              </Button>
            </div>
            <p className="text-xs text-amber-800">
              این توکن فقط یک‌بار نمایش داده می‌شود و در مرورگر ذخیره نمی‌شود. آن را کپی و به‌صورت
              امن برای کاربر ارسال کنید.
            </p>
            <div className="flex flex-wrap items-center gap-2">
              <code
                dir="ltr"
                data-testid="one-time-invite-token-value"
                className="rounded border bg-background px-2.5 py-1.5 font-mono text-xs select-all"
              >
                {ephemeralToken.token}
              </code>
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={() => void handleCopyToken()}
              >
                {copied ? (
                  <>
                    <Check className="me-1.5 size-3.5" aria-hidden />
                    کپی شد
                  </>
                ) : (
                  <>
                    <Copy className="me-1.5 size-3.5" aria-hidden />
                    کپی توکن
                  </>
                )}
              </Button>
            </div>
            <p className="text-xs text-muted-foreground" dir="ltr">
              Accept route: /accept-invite?token={ephemeralToken.token}
            </p>
          </div>
        ) : null}
      </SectionCard>

      <SectionCard
        title="فهرست دعوت‌نامه‌ها"
        description="وضعیت، تاریخ انقضا و مدیریت دعوت‌نامه‌های صادرشده برای این فضای کاری."
      >
        {loading ? (
          <div className="flex items-center gap-2 py-8 text-sm text-muted-foreground" role="status">
            <Loader2 className="size-4 animate-spin" aria-hidden />
            <span>در حال بارگذاری دعوت‌نامه‌ها...</span>
          </div>
        ) : invitations.length === 0 ? (
          <EmptyState
            icon={Mail}
            title="دعوت‌نامه‌ای ثبت نشده است"
            description="برای افزودن همکار جدید از فرم بالا دعوت‌نامه ارسال کنید."
          />
        ) : (
          <div className="overflow-x-auto">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead className="text-start">ایمیل</TableHead>
                  <TableHead className="text-start">نقش</TableHead>
                  <TableHead className="text-start">نوع کاربر</TableHead>
                  <TableHead className="text-start">وضعیت</TableHead>
                  <TableHead className="text-start">انقضا</TableHead>
                  <TableHead className="text-start">عملیات</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {invitations.map((inv) => {
                  const isPending = inv.accepted_at === null;
                  const isProtectedOwnerForAdmin = !isOwner && inv.role === "owner";
                  return (
                    <TableRow key={inv.id}>
                      <TableCell className="font-medium" dir="ltr">
                        {inv.email}
                      </TableCell>
                      <TableCell>{ROLE_LABELS[inv.role]}</TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {inv.kind === "existing_user" ? "کاربر موجود" : "کاربر جدید"}
                      </TableCell>
                      <TableCell>{invitationStatusBadge(inv)}</TableCell>
                      <TableCell className="text-xs text-muted-foreground">
                        {new Date(inv.expires_at).toLocaleString("fa-IR")}
                      </TableCell>
                      <TableCell>
                        {!isPending ? (
                          <span className="text-xs text-muted-foreground">
                            پذیرفته‌شده در {new Date(inv.accepted_at!).toLocaleDateString("fa-IR")}
                          </span>
                        ) : isProtectedOwnerForAdmin ? (
                          <span className="text-xs text-muted-foreground">محافظت‌شده (مالک)</span>
                        ) : (
                          <div className="flex flex-wrap items-center gap-2">
                            <Button
                              type="button"
                              variant="outline"
                              size="sm"
                              disabled={mutating}
                              onClick={() => setPendingAction({ kind: "resend", invitation: inv })}
                            >
                              <RefreshCw className="me-1.5 size-3.5" aria-hidden />
                              ارسال مجدد
                            </Button>
                            <Button
                              type="button"
                              variant="outline"
                              size="sm"
                              disabled={mutating}
                              onClick={() => setPendingAction({ kind: "revoke", invitation: inv })}
                            >
                              <Trash2 className="me-1.5 size-3.5" aria-hidden />
                              لغو دعوت
                            </Button>
                          </div>
                        )}
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </div>
        )}
      </SectionCard>

      <AlertDialog
        open={pendingAction !== null}
        onOpenChange={(open) => {
          if (!open && !mutating) setPendingAction(null);
        }}
      >
        <AlertDialogContent dir="rtl">
          <AlertDialogHeader>
            <AlertDialogTitle>
              {pendingAction?.kind === "revoke"
                ? "تأیید لغو دعوت‌نامه"
                : "تأیید ارسال مجدد دعوت‌نامه"}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {pendingAction?.kind === "revoke"
                ? `آیا از لغو دعوت‌نامه ${pendingAction.invitation.email} اطمینان دارید؟`
                : pendingAction
                  ? `آیا از ارسال مجدد دعوت‌نامه برای ${pendingAction.invitation.email} اطمینان دارید؟ برای کاربران جدید توکن قبلی جایگزین خواهد شد.`
                  : ""}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={mutating}>انصراف</AlertDialogCancel>
            <AlertDialogAction
              disabled={mutating}
              onClick={(e) => {
                e.preventDefault();
                void confirmAction();
              }}
            >
              {mutating ? "در حال انجام..." : "تأیید"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </div>
  );
}

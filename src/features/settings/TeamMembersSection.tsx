import { useCallback, useEffect, useState } from "react";
import { AlertCircle, Loader2, Shield, UserCheck, Users, UserX } from "lucide-react";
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
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { IcpeApiError, icpeClient } from "@/lib/api/icpeClient";
import type { TenantMemberDto, TenantMemberStatusUpdate, TenantRole } from "@/types/settings";

const ROLE_LABELS: Record<TenantRole, string> = {
  owner: "مالک (Owner)",
  admin: "مدیر (Admin)",
  editor: "ویرایشگر (Editor)",
  viewer: "بیننده (Viewer)",
};

const ALL_ROLES: TenantRole[] = ["owner", "admin", "editor", "viewer"];
const ADMIN_ASSIGNABLE_ROLES: TenantRole[] = ["admin", "editor", "viewer"];

type PendingMemberMutation =
  | { kind: "role"; member: TenantMemberDto; nextRole: TenantRole }
  | { kind: "status"; member: TenantMemberDto; nextStatus: TenantMemberStatusUpdate };

function formatMemberError(err: unknown): string {
  if (err instanceof IcpeApiError) {
    if (err.status === 403) {
      return "شما مجوز تغییر نقش یا وضعیت این عضو را ندارید.";
    }
    if (err.status === 409) {
      return err.message || "امکان تغییر آخرین مالک فعال یا عملیات متعارض وجود ندارد.";
    }
    return err.message;
  }
  return "خطا در ارتباط با سرور هنگام به‌روزرسانی عضو.";
}

function statusBadge(status: TenantMemberDto["status"]) {
  if (status === "active") return <StatusBadge tone="success">فعال</StatusBadge>;
  if (status === "suspended") return <StatusBadge tone="danger">تعلیق‌شده</StatusBadge>;
  return <StatusBadge tone="info">دعوت‌شده</StatusBadge>;
}

export function TeamMembersSection({ currentUserRole }: { currentUserRole: TenantRole }) {
  const [members, setMembers] = useState<TenantMemberDto[]>([]);
  const [loading, setLoading] = useState(true);
  const [mutating, setMutating] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [pendingMutation, setPendingMutation] = useState<PendingMemberMutation | null>(null);

  const isOwner = currentUserRole === "owner";
  const assignableRoles = isOwner ? ALL_ROLES : ADMIN_ASSIGNABLE_ROLES;

  const loadMembers = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const list = await icpeClient.listTenantMembers();
      setMembers(list);
    } catch (err) {
      setError(formatMemberError(err));
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadMembers();
  }, [loadMembers]);

  async function confirmMutation() {
    if (!pendingMutation) return;
    setMutating(true);
    setError(null);
    try {
      if (pendingMutation.kind === "role") {
        await icpeClient.updateTenantMember(pendingMutation.member.user_id, {
          role: pendingMutation.nextRole,
        });
      } else {
        await icpeClient.updateTenantMember(pendingMutation.member.user_id, {
          status: pendingMutation.nextStatus,
        });
      }
      setPendingMutation(null);
      await loadMembers();
    } catch (err) {
      setError(formatMemberError(err));
      setPendingMutation(null);
    } finally {
      setMutating(false);
    }
  }

  return (
    <SectionCard
      title="اعضا و نقش‌های فضای کاری"
      description="مدیریت نقش و وضعیت دسترسی اعضای فعلی. برای محافظت از فضای کاری، تغییر نقش و تعلیق نیازمند تأیید است."
      actions={<Shield className="size-4 text-muted-foreground" aria-hidden />}
    >
      {error ? (
        <div
          role="alert"
          className="mb-4 flex items-start gap-2 rounded-lg border border-destructive/30 bg-destructive/10 px-3 py-2 text-sm text-destructive"
        >
          <AlertCircle className="mt-0.5 size-4 shrink-0" aria-hidden />
          <span>{error}</span>
        </div>
      ) : null}

      {loading ? (
        <div className="flex items-center gap-2 py-8 text-sm text-muted-foreground" role="status">
          <Loader2 className="size-4 animate-spin" aria-hidden />
          <span>در حال بارگذاری فهرست اعضا...</span>
        </div>
      ) : members.length === 0 ? (
        <EmptyState
          icon={Users}
          title="عضوی یافت نشد"
          description="هنوز عضوی در این فضای کاری ثبت نشده است."
        />
      ) : (
        <div className="overflow-x-auto">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead className="text-start">نام نمایشی</TableHead>
                <TableHead className="text-start">ایمیل</TableHead>
                <TableHead className="text-start">نقش</TableHead>
                <TableHead className="text-start">وضعیت</TableHead>
                <TableHead className="text-start">آخرین ورود</TableHead>
                <TableHead className="text-start">تاریخ عضویت</TableHead>
                <TableHead className="text-start">عملیات</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {members.map((member) => {
                const isProtectedOwnerForAdmin = !isOwner && member.role === "owner";
                return (
                  <TableRow key={member.user_id}>
                    <TableCell className="font-medium">{member.display_name}</TableCell>
                    <TableCell className="text-muted-foreground" dir="ltr">
                      {member.email}
                    </TableCell>
                    <TableCell>
                      {isProtectedOwnerForAdmin ? (
                        <span className="text-sm font-medium">{ROLE_LABELS[member.role]}</span>
                      ) : (
                        <select
                          aria-label={`نقش ${member.display_name}`}
                          value={member.role}
                          disabled={mutating}
                          onChange={(e) => {
                            const nextRole = e.target.value as TenantRole;
                            if (nextRole !== member.role) {
                              setPendingMutation({ kind: "role", member, nextRole });
                            }
                          }}
                          className="h-8 rounded-md border border-input bg-background px-2 text-xs focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
                        >
                          {assignableRoles.map((role) => (
                            <option key={role} value={role}>
                              {ROLE_LABELS[role]}
                            </option>
                          ))}
                        </select>
                      )}
                    </TableCell>
                    <TableCell>{statusBadge(member.status)}</TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {member.last_login_at
                        ? new Date(member.last_login_at).toLocaleDateString("fa-IR")
                        : "هرگز"}
                    </TableCell>
                    <TableCell className="text-xs text-muted-foreground">
                      {new Date(member.created_at).toLocaleDateString("fa-IR")}
                    </TableCell>
                    <TableCell>
                      {isProtectedOwnerForAdmin ? (
                        <span className="text-xs text-muted-foreground">محافظت‌شده (مالک)</span>
                      ) : member.status === "active" ? (
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          disabled={mutating}
                          onClick={() =>
                            setPendingMutation({
                              kind: "status",
                              member,
                              nextStatus: "suspended",
                            })
                          }
                        >
                          <UserX className="me-1.5 size-3.5" aria-hidden />
                          تعلیق
                        </Button>
                      ) : member.status === "suspended" ? (
                        <Button
                          type="button"
                          variant="outline"
                          size="sm"
                          disabled={mutating}
                          onClick={() =>
                            setPendingMutation({
                              kind: "status",
                              member,
                              nextStatus: "active",
                            })
                          }
                        >
                          <UserCheck className="me-1.5 size-3.5" aria-hidden />
                          فعال‌سازی
                        </Button>
                      ) : (
                        <span className="text-xs text-muted-foreground">در انتظار پذیرش دعوت</span>
                      )}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}

      <AlertDialog
        open={pendingMutation !== null}
        onOpenChange={(open) => {
          if (!open && !mutating) setPendingMutation(null);
        }}
      >
        <AlertDialogContent dir="rtl">
          <AlertDialogHeader>
            <AlertDialogTitle>
              {pendingMutation?.kind === "role"
                ? "تأیید تغییر نقش عضو"
                : pendingMutation?.nextStatus === "suspended"
                  ? "تأیید تعلیق عضو"
                  : "تأیید فعال‌سازی عضو"}
            </AlertDialogTitle>
            <AlertDialogDescription>
              {pendingMutation?.kind === "role"
                ? `آیا از تغییر نقش «${pendingMutation.member.display_name}» به «${ROLE_LABELS[pendingMutation.nextRole]}» اطمینان دارید؟`
                : pendingMutation?.nextStatus === "suspended"
                  ? `آیا از تعلیق دسترسی «${pendingMutation.member.display_name}» (${pendingMutation.member.email}) اطمینان دارید؟`
                  : pendingMutation
                    ? `آیا از فعال‌سازی مجدد «${pendingMutation.member.display_name}» (${pendingMutation.member.email}) اطمینان دارید؟`
                    : ""}
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel disabled={mutating}>انصراف</AlertDialogCancel>
            <AlertDialogAction
              disabled={mutating}
              onClick={(e) => {
                e.preventDefault();
                void confirmMutation();
              }}
            >
              {mutating ? "در حال اعمال..." : "تأیید و اعمال"}
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </SectionCard>
  );
}

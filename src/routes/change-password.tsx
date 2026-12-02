import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { ChangePasswordPage } from "@/features/auth/ChangePasswordPage";

export const Route = createFileRoute("/change-password")({
  head: () => ({
    meta: [{ title: "تغییر رمز عبور | ICPE" }],
  }),
  component: Page,
});

function Page() {
  const navigate = useNavigate();
  return <ChangePasswordPage onNavigate={(to) => void navigate({ to })} />;
}

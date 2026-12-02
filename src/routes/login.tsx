import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { LoginPage } from "@/features/auth/LoginPage";

interface LoginSearch {
  redirect?: string;
  reason?: string;
}

export const Route = createFileRoute("/login")({
  validateSearch: (search: Record<string, unknown>): LoginSearch => ({
    ...(typeof search["redirect"] === "string" ? { redirect: search["redirect"] } : {}),
    ...(typeof search["reason"] === "string" ? { reason: search["reason"] } : {}),
  }),
  head: () => ({
    meta: [{ title: "ورود | ICPE" }],
  }),
  component: Page,
});

function Page() {
  const search = Route.useSearch();
  const navigate = useNavigate();
  return (
    <LoginPage
      redirectTo={search.redirect}
      reason={search.reason}
      onNavigate={(to) => void navigate({ to })}
    />
  );
}

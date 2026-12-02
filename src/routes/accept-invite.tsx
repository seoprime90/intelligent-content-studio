import { createFileRoute, useNavigate } from "@tanstack/react-router";
import { AcceptInvitePage } from "@/features/auth/AcceptInvitePage";

interface AcceptInviteSearch {
  token?: string;
}

export const Route = createFileRoute("/accept-invite")({
  validateSearch: (search: Record<string, unknown>): AcceptInviteSearch => ({
    ...(typeof search["token"] === "string" ? { token: search["token"] } : {}),
  }),
  head: () => ({
    meta: [{ title: "پذیرش دعوت‌نامه | ICPE" }],
  }),
  component: Page,
});

function Page() {
  const search = Route.useSearch();
  const navigate = useNavigate();
  return (
    <AcceptInvitePage initialToken={search.token} onNavigate={(to) => void navigate({ to })} />
  );
}

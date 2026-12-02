import { createFileRoute } from "@tanstack/react-router";
import { InvitationsPage } from "@/features/auth/InvitationsPage";

export const Route = createFileRoute("/invitations")({
  head: () => ({
    meta: [{ title: "دعوت‌نامه‌ها | ICPE" }],
  }),
  component: InvitationsPage,
});

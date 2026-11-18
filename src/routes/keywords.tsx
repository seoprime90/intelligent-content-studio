import { createFileRoute } from "@tanstack/react-router";
import { KeywordsLayout } from "@/features/keywords/KeywordsLayout";

export const Route = createFileRoute("/keywords")({
  component: KeywordsLayout,
});

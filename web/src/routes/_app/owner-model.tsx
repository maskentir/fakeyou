import { createFileRoute } from "@tanstack/react-router";
import { OwnerModelPage } from "@/features/owner-model/owner-model-page";

export const Route = createFileRoute("/_app/owner-model")({
  validateSearch: (search: Record<string, unknown>): { twin?: string } =>
    typeof search.twin === "string" ? { twin: search.twin } : {},
  component: OwnerModelRoute,
});

function OwnerModelRoute() {
  const { twin } = Route.useSearch();
  return <OwnerModelPage twin={twin} />;
}

import { createFileRoute } from "@tanstack/react-router";
import { isKind, isStatus } from "@/features/decisions/decision-labels";
import { type DecisionFilters, DecisionsPage } from "@/features/decisions/decisions-page";

export const Route = createFileRoute("/_app/decisions/")({
  validateSearch: (search: Record<string, unknown>): DecisionFilters => ({
    kind: isKind(search.kind) ? search.kind : undefined,
    status: isStatus(search.status) ? search.status : undefined,
  }),
  component: DecisionsRoute,
});

function DecisionsRoute() {
  return <DecisionsPage filters={Route.useSearch()} />;
}

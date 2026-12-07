import { createFileRoute } from "@tanstack/react-router";
import { DecisionPage } from "@/features/decisions/decision-page";

export const Route = createFileRoute("/_app/decisions/$recordId")({
  component: DecisionRoute,
});

function DecisionRoute() {
  const { recordId } = Route.useParams();
  return <DecisionPage key={recordId} recordId={recordId} />;
}

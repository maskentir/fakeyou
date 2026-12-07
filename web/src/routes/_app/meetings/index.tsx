import { createFileRoute } from "@tanstack/react-router";
import { MeetingsPage } from "@/features/meetings/meetings-page";

export const Route = createFileRoute("/_app/meetings/")({
  validateSearch: (search: Record<string, unknown>): { forgotten?: boolean } =>
    search.forgotten === true || search.forgotten === "true" ? { forgotten: true } : {},
  component: MeetingsRoute,
});

function MeetingsRoute() {
  const { forgotten } = Route.useSearch();
  return <MeetingsPage forgotten={forgotten === true} />;
}

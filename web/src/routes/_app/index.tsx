import { createFileRoute } from "@tanstack/react-router";
import { UpcomingPage } from "@/features/calendar/upcoming-page";

export const Route = createFileRoute("/_app/")({
  component: UpcomingPage,
});

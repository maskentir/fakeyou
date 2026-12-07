import { useQuery } from "@tanstack/react-query";
import { listSessionsOptions } from "@/api/@tanstack/react-query.gen";
import { meetingTitle } from "@/features/meetings/session-labels";

const TITLES_FRESH_MS = 60_000;

export function useMeetingTitles(): (meetingId: string) => string {
  const sessions = useQuery({ ...listSessionsOptions(), staleTime: TITLES_FRESH_MS });
  const titles = new Map(
    (sessions.data ?? []).map((session) => [session.meeting_id, meetingTitle(session)]),
  );
  return (meetingId) => titles.get(meetingId) ?? meetingId;
}

import { useQuery } from "@tanstack/react-query";
import { listSessionsOptions } from "@/api/@tanstack/react-query.gen";

export function useMeetingTitles(): (meetingId: string) => string {
  const sessions = useQuery(listSessionsOptions());
  const titles = new Map(
    (sessions.data ?? []).map((session) => [
      session.meeting_id,
      session.title ?? session.meeting_id,
    ]),
  );
  return (meetingId) => titles.get(meetingId) ?? meetingId;
}

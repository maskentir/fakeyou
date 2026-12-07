import { useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { listSessionsQueryKey, readSessionQueryKey } from "@/api/@tanstack/react-query.gen";

export const SESSION_EVENTS = ["phase_changed", "session_ended", "fault"] as const;
export const LIVE_REFRESH_MS = 10_000;

export function sessionEventsPath(meetingId: string): string {
  return `/v1/sessions/${encodeURIComponent(meetingId)}/events`;
}

export function useSessionEvents(meetingId: string, enabled: boolean) {
  const queryClient = useQueryClient();
  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") {
      return;
    }
    const source = new EventSource(sessionEventsPath(meetingId));
    const refresh = () => {
      void queryClient.invalidateQueries({
        queryKey: readSessionQueryKey({ path: { meeting_id: meetingId } }),
      });
      void queryClient.invalidateQueries({ queryKey: listSessionsQueryKey() });
    };
    for (const name of SESSION_EVENTS) {
      source.addEventListener(name, refresh);
    }
    source.addEventListener("session_ended", () => source.close());
    source.onerror = () => {
      if (source.readyState === EventSource.CLOSED) {
        refresh();
      }
    };
    return () => source.close();
  }, [meetingId, enabled, queryClient]);
}

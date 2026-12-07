import { useQuery } from "@tanstack/react-query";
import { readCalendarOptions } from "@/api/@tanstack/react-query.gen";
import { ApiError } from "@/lib/api-error";

export const CALENDAR_NOT_CONNECTED = "calendar.not_connected";

export function useCalendar() {
  const calendar = useQuery(readCalendarOptions());
  const notConnected =
    calendar.error instanceof ApiError && calendar.error.code === CALENDAR_NOT_CONNECTED;
  return { calendar, notConnected };
}

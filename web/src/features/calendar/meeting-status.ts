import type { CalendarMeetingView } from "@/api/types.gen";

export type Tone = "go" | "done" | "idle" | "warn";

export type MeetingStatus = {
  label: string;
  tone: Tone;
  detail?: string;
  canSkip: boolean;
  canUnskip: boolean;
};

const SETUP_NEEDED: Record<string, string> = {
  auto_join_off: "Auto-join is off.",
  no_twin: "No twin is chosen for the calendar.",
  no_join_profile: "The twin has no join profile yet.",
};

const SETTLED: Record<string, { label: string; tone: Tone }> = {
  joined: { label: "Joined", tone: "done" },
  meeting_ended: { label: "Ended", tone: "idle" },
  stopped_by_owner: { label: "Stopped", tone: "idle" },
};

export function meetingStatus(meeting: CalendarMeetingView, ready: boolean): MeetingStatus {
  const free = meeting.meeting_id === null;
  if (meeting.skipped) {
    return { label: "Skipped", tone: "idle", canSkip: false, canUnskip: true };
  }
  const setupFixed = ready && meeting.outcome !== null && meeting.outcome in SETUP_NEEDED;
  const outcome = setupFixed ? null : meeting.outcome;
  if (outcome === null) {
    return ready
      ? { label: "Will join", tone: "go", canSkip: free, canUnskip: false }
      : { label: "Not ready", tone: "idle", canSkip: free, canUnskip: false };
  }
  const settled = SETTLED[outcome];
  if (settled) {
    return { ...settled, canSkip: false, canUnskip: false };
  }
  const setup = SETUP_NEEDED[outcome];
  if (setup) {
    return { label: "Needs setup", tone: "warn", detail: setup, canSkip: free, canUnskip: false };
  }
  if (outcome === "account.limit_reached") {
    return {
      label: "Quota reached",
      tone: "warn",
      detail: "Today's meeting or live-minute allowance is used up.",
      canSkip: free,
      canUnskip: false,
    };
  }
  return {
    label: "Could not join",
    tone: "warn",
    detail: outcome,
    canSkip: free,
    canUnskip: false,
  };
}

export function byDay(meetings: CalendarMeetingView[]): CalendarMeetingView[][] {
  const days = new Map<string, CalendarMeetingView[]>();
  for (const meeting of meetings) {
    const key = new Date(meeting.starts_at).toDateString();
    days.set(key, [...(days.get(key) ?? []), meeting]);
  }
  return [...days.values()];
}

const DAY = new Intl.DateTimeFormat(undefined, { weekday: "long", day: "numeric", month: "long" });
const TIME = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });

export function dayLabel(iso: string): string {
  return DAY.format(new Date(iso));
}

export function timeRange(starts: string, ends: string): string {
  return `${TIME.format(new Date(starts))} – ${TIME.format(new Date(ends))}`;
}

import type { CalendarMeetingView } from "@/api/types.gen";

export type Tone = "go" | "done" | "idle" | "warn";

export type MeetingStatus = {
  label: string;
  tone: Tone;
  detail?: string;
  code?: string;
  canSkip: boolean;
  canUnskip: boolean;
};

type Explanation = { label: string; detail: string };

const RETRYING =
  "FakeYou hit a problem on its side. It keeps trying until the meeting is under way.";
const FIX_PROFILE = "The twin's join profile no longer works. Open Setup and save it again.";

const EXPLANATIONS: Record<string, Explanation> = {
  "account.limit_reached": {
    label: "Quota reached",
    detail: "Today's meeting or live-minute allowance is used up.",
  },
  "twin.unknown": {
    label: "Needs setup",
    detail: "The calendar's twin was retired. Pick another twin in Setup.",
  },
  "twin.join_profile_stale": { label: "Needs setup", detail: FIX_PROFILE },
  "twin.join_profile_missing": {
    label: "Needs setup",
    detail: "The twin has no join profile yet.",
  },
  "meeting.persona_language_mismatch": {
    label: "Needs setup",
    detail: "The twin's language differs from the meetings' language. Save its profile again.",
  },
  "meeting.link_invalid": {
    label: "Could not join",
    detail: "The event's Google Meet link could not be used.",
  },
};

const FAMILIES: [prefix: string, explanation: Explanation][] = [
  ["meeting.", { label: "Needs setup", detail: FIX_PROFILE }],
  ["persona.", { label: "Needs setup", detail: FIX_PROFILE }],
  ["database.", { label: "Retrying", detail: RETRYING }],
  ["internal", { label: "Retrying", detail: RETRYING }],
];

export function explainOutcome(outcome: string): Explanation {
  return (
    EXPLANATIONS[outcome] ??
    FAMILIES.find(([prefix]) => outcome.startsWith(prefix))?.[1] ?? {
      label: "Could not join",
      detail: "The twin could not be sent to this meeting.",
    }
  );
}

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
    if (!meeting.attended) {
      return {
        label: "Not RSVP'd",
        tone: "idle",
        detail: "The twin won't auto-join this one. Send it manually if you plan to attend.",
        canSkip: free,
        canUnskip: true,
      };
    }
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
  return {
    ...explainOutcome(outcome),
    tone: "warn",
    code: outcome,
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

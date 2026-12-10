import { describe, expect, it } from "vitest";
import type { CalendarMeetingView } from "@/api/types.gen";
import { meetingStatus } from "./meeting-status";

const MEETING: CalendarMeetingView = {
  event_id: "evt",
  title: "Weekly sync",
  meet_link: "https://meet.google.com/abc-defg-hij",
  starts_at: "2026-12-08T09:00:00Z",
  ends_at: "2026-12-08T10:00:00Z",
  meeting_id: null,
  outcome: null,
  skipped: false,
  attended: true,
};

describe("meetingStatus", () => {
  it("says an untouched meeting will be joined and can be skipped", () => {
    expect(meetingStatus(MEETING, true)).toMatchObject({
      label: "Will join",
      tone: "go",
      canSkip: true,
    });
  });

  it("labels an unattended meeting manual-only instead of will-join", () => {
    expect(meetingStatus({ ...MEETING, attended: false }, true)).toMatchObject({
      label: "Not RSVP'd",
      tone: "idle",
      canSkip: true,
      canUnskip: true,
    });
  });

  it("only offers unskip for a skipped meeting", () => {
    expect(meetingStatus({ ...MEETING, skipped: true }, true)).toMatchObject({
      label: "Skipped",
      canSkip: false,
      canUnskip: true,
    });
  });

  it("explains why a meeting needs setup", () => {
    expect(meetingStatus({ ...MEETING, outcome: "no_join_profile" }, false)).toMatchObject({
      label: "Needs setup",
      detail: "The twin has no join profile yet.",
    });
    expect(meetingStatus({ ...MEETING, outcome: "no_join_profile" }, true).label).toBe("Will join");
  });

  it("cannot skip a meeting the twin is already in", () => {
    const joined = { ...MEETING, outcome: "joined", meeting_id: "cal_1" };

    expect(meetingStatus(joined, true)).toMatchObject({ label: "Joined", canSkip: false });
  });

  it.each([
    [
      "account.limit_reached",
      "Quota reached",
      "Today's meeting or live-minute allowance is used up.",
    ],
    ["twin.unknown", "Needs setup", "The calendar's twin was retired. Pick another twin in Setup."],
    [
      "meeting.memory_requires_converse",
      "Needs setup",
      "The twin's join profile no longer works. Open Setup and save it again.",
    ],
    [
      "persona.identity_mismatch",
      "Needs setup",
      "The twin's join profile no longer works. Open Setup and save it again.",
    ],
    [
      "internal: TypeError",
      "Retrying",
      "FakeYou hit a problem on its side. It keeps trying until the meeting is under way.",
    ],
    [
      "database.unreachable",
      "Retrying",
      "FakeYou hit a problem on its side. It keeps trying until the meeting is under way.",
    ],
    ["browser.failed", "Could not join", "The twin could not be sent to this meeting."],
  ])("explains %s in plain words and keeps the code", (outcome, label, detail) => {
    expect(meetingStatus({ ...MEETING, outcome }, true)).toMatchObject({
      label,
      detail,
      code: outcome,
      tone: "warn",
    });
  });
});

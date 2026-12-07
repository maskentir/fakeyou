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
};

describe("meetingStatus", () => {
  it("says an untouched meeting will be joined and can be skipped", () => {
    expect(meetingStatus(MEETING, true)).toMatchObject({
      label: "Will join",
      tone: "go",
      canSkip: true,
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

  it("reports quota refusals and unknown errors as warnings", () => {
    expect(meetingStatus({ ...MEETING, outcome: "account.limit_reached" }, true).label).toBe(
      "Quota reached",
    );
    expect(meetingStatus({ ...MEETING, outcome: "browser.failed" }, true)).toMatchObject({
      label: "Could not join",
      detail: "browser.failed",
    });
  });
});

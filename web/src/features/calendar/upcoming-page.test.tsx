import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { json, renderWithQueries, stubApi } from "@/test-support";
import { MeetingRow } from "./upcoming-page";

const MEETING = {
  event_id: "evt_1",
  title: "Design review",
  meet_link: "https://meet.google.com/abc-defg-hij",
  starts_at: "2026-12-08T09:00:00Z",
  ends_at: "2026-12-08T10:00:00Z",
  meeting_id: null,
  outcome: null,
  skipped: false,
};

describe("MeetingRow", () => {
  it("skips a meeting the twin has not joined yet", async () => {
    const exchanges = stubApi(() => json({ ...MEETING, skipped: true }));

    renderWithQueries(
      <ul>
        <MeetingRow meeting={MEETING} autoJoin index={0} />
      </ul>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Skip" }));

    await waitFor(() =>
      expect(exchanges).toContainEqual(
        expect.objectContaining({ method: "POST", path: "/v1/calendar/meetings/evt_1/skip" }),
      ),
    );
    expect(screen.getByText("Will join")).toBeTruthy();
  });

  it("shows why the API refused", async () => {
    stubApi(() =>
      json({ error: { code: "calendar.meeting_unknown", message: "no such meeting: evt_1" } }, 404),
    );

    renderWithQueries(
      <ul>
        <MeetingRow meeting={MEETING} autoJoin index={0} />
      </ul>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Skip" }));

    expect((await screen.findByRole("alert")).textContent).toBe("no such meeting: evt_1");
  });
});

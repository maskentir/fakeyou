import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { json, renderInRouter, renderWithQueries, stubApi } from "@/test-support";
import { CalendarStrip, MeetingList, MeetingRow } from "./upcoming-page";

const MEETING = {
  event_id: "evt_1",
  title: "Design review",
  meet_link: "https://meet.google.com/abc-defg-hij",
  starts_at: "2026-12-08T09:00:00Z",
  ends_at: "2026-12-08T10:00:00Z",
  meeting_id: null,
  outcome: null,
  skipped: false,
  attended: true,
};

describe("MeetingList", () => {
  it("shows the meeting as skipped once the skip goes through", async () => {
    let skipped = false;
    const exchanges = stubApi(({ method }) => {
      if (method === "POST") {
        skipped = true;
        return json({ ...MEETING, skipped });
      }
      return json([{ ...MEETING, skipped }]);
    });

    renderWithQueries(<MeetingList ready />);
    const row = (await screen.findByText("Design review")).closest("li");
    if (row === null) {
      throw new Error("the meeting row is missing");
    }
    expect(within(row).getByText("Will join")).toBeTruthy();
    fireEvent.click(within(row).getByRole("button", { name: "Skip" }));

    expect(await within(row).findByText("Skipped")).toBeTruthy();
    expect(within(row).getByRole("button", { name: "Send twin" })).toBeTruthy();
    expect(exchanges.map(({ method, path }) => `${method} ${path}`)).toEqual([
      "GET /v1/calendar/meetings",
      "POST /v1/calendar/meetings/evt_1/skip",
      "GET /v1/calendar/meetings",
    ]);
  });

  it("does not promise a join while auto-join is not ready", async () => {
    stubApi(() => json([{ ...MEETING, outcome: "no_join_profile" }]));

    renderWithQueries(<MeetingList ready={false} />);

    expect(await screen.findByText("Needs setup")).toBeTruthy();
  });
});

describe("MeetingRow", () => {
  it("shows why the API refused a skip", async () => {
    stubApi(() =>
      json({ error: { code: "calendar.meeting_unknown", message: "no such meeting: evt_1" } }, 404),
    );

    renderWithQueries(
      <ul>
        <MeetingRow meeting={MEETING} ready index={0} />
      </ul>,
    );
    fireEvent.click(screen.getByRole("button", { name: "Skip" }));

    expect((await screen.findByRole("alert")).textContent).toBe("no such meeting: evt_1");
  });

  it("keeps the technical code behind a disclosure", async () => {
    stubApi(() => json({}));

    renderWithQueries(
      <ul>
        <MeetingRow meeting={{ ...MEETING, outcome: "meeting.link_invalid" }} ready index={0} />
      </ul>,
    );

    expect(await screen.findByText("Could not join")).toBeTruthy();
    expect(screen.getByText("The event's Google Meet link could not be used.")).toBeTruthy();
    expect(screen.getAllByText("Code: meeting.link_invalid")).toHaveLength(1);
    const detail = screen.getByText("Code: meeting.link_invalid");
    const disclosure = detail.closest("details");
    expect(disclosure).toBeTruthy();
    expect((disclosure as HTMLDetailsElement).open).toBe(false);
    expect(within(disclosure as HTMLElement).getByText("Technical detail")).toBeTruthy();
  });

  it("shows no disclosure for a meeting that will join", async () => {
    stubApi(() => json({}));

    renderWithQueries(
      <ul>
        <MeetingRow meeting={MEETING} ready index={0} />
      </ul>,
    );

    expect(await screen.findByText("Will join")).toBeTruthy();
    expect(screen.queryByText("Technical detail")).toBeNull();
  });

  it("drops a setup outcome the current setup already fixed", async () => {
    stubApi(() => json({}));

    renderWithQueries(
      <ul>
        <MeetingRow meeting={{ ...MEETING, outcome: "auto_join_off" }} ready index={0} />
      </ul>,
    );

    await waitFor(() => expect(screen.getByText("Will join")).toBeTruthy());
  });
});

describe("CalendarStrip", () => {
  const CALENDAR = {
    auto_join: true,
    connected_at: "2026-12-01T00:00:00Z",
    last_synced_at: null,
    scopes: "",
    twin_id: "twin_1",
  };

  it("explains a failed sync and keeps the raw error behind a disclosure", async () => {
    stubApi(() => json({}));

    await renderInRouter(
      <CalendarStrip
        calendar={{ ...CALENDAR, last_error: "calendar sync timed out" }}
        twinName="Rani's notetaker"
        ready
      />,
      { at: "/" },
    );

    const banner = await screen.findByRole("alert");
    expect(banner.textContent).toContain("keeps retrying while auto-join is on");
    expect(banner.textContent).not.toContain("calendar sync timed out");
    expect(
      screen.getByRole("link", { name: "Reconnect Google Calendar" }).getAttribute("href"),
    ).toBe("/v1/auth/google/start?consent=1");
    const detail = screen.getByText("calendar sync timed out");
    const disclosure = detail.closest("details");
    expect(disclosure).toBeTruthy();
    expect((disclosure as HTMLDetailsElement).open).toBe(false);
    expect(within(disclosure as HTMLElement).getByText("Technical detail")).toBeTruthy();
  });

  it("sends a revoked calendar straight to reconnecting", async () => {
    stubApi(() => json({}));

    await renderInRouter(
      <CalendarStrip
        calendar={{
          ...CALENDAR,
          last_error: "calendar sync failed: token refresh refused: calendar access revoked",
        }}
        twinName="Rani's notetaker"
        ready={false}
      />,
      { at: "/" },
    );

    const banner = await screen.findByRole("alert");
    expect(banner.textContent).toContain("connection no longer works");
    expect(banner.textContent).not.toContain("keeps retrying");
    expect(
      screen.getByRole("link", { name: "Reconnect Google Calendar" }).getAttribute("href"),
    ).toBe("/v1/auth/google/start?consent=1");
  });
});

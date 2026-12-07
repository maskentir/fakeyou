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
        <MeetingRow meeting={{ ...MEETING, outcome: "browser.failed" }} ready index={0} />
      </ul>,
    );

    expect(await screen.findByText("Could not join")).toBeTruthy();
    expect(screen.getByText("The twin could not be sent to this meeting.")).toBeTruthy();
    const detail = screen.getByText("Code: browser.failed");
    const disclosure = detail.closest("details");
    expect(disclosure).toBeTruthy();
    expect((disclosure as HTMLDetailsElement).open).toBe(false);
    expect(within(disclosure as HTMLElement).getByText("Technical detail")).toBeTruthy();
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
  it("explains a failed sync and keeps the raw error behind a disclosure", async () => {
    stubApi(() => json({}));

    await renderInRouter(
      <CalendarStrip
        calendar={{
          auto_join: true,
          connected_at: "2026-12-01T00:00:00Z",
          last_error: "boom: the calendar exploded",
          last_synced_at: null,
          scopes: "",
          twin_id: "twin_1",
        }}
        twinName="Rani's notetaker"
        ready
      />,
      { at: "/" },
    );

    const banner = await screen.findByRole("alert");
    expect(banner.textContent).toContain("keeps retrying");
    const detail = within(banner).getByText("boom: the calendar exploded");
    const disclosure = detail.closest("details");
    expect(disclosure).toBeTruthy();
    expect((disclosure as HTMLDetailsElement).open).toBe(false);
  });
});

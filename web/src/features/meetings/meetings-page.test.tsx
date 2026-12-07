import { screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { json, renderInRouter, stubApi } from "@/test-support";
import { MeetingsPage } from "./meetings-page";
import { LIVE, SESSION } from "./session-fixtures";

describe("MeetingsPage", () => {
  it("puts the live meeting first and explains how past ones ended", async () => {
    stubApi(() => json([SESSION, LIVE]));

    await renderInRouter(<MeetingsPage />);

    const live = await screen.findByRole("region", { name: "Live now" });
    const past = screen.getByRole("region", { name: "Past meetings" });
    expect(within(live).getByText("cal_2")).toBeTruthy();
    expect(within(live).getByText("In the meeting")).toBeTruthy();
    expect(within(past).getByText("Weekly eng sync")).toBeTruthy();
    expect(within(past).getByText("The host ended the meeting.")).toBeTruthy();
  });

  it("says when there is nothing yet", async () => {
    stubApi(() => json([]));

    await renderInRouter(<MeetingsPage />);

    expect(await screen.findByText("No meetings yet")).toBeTruthy();
  });
});

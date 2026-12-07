import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { json, renderInRouter, stubApi } from "@/test-support";
import { MeetingPage } from "./meeting-page";
import { LIVE, REPORT, SESSION } from "./session-fixtures";

const MISSING = { status: "missing", review_status: "unreviewed", cached: false, report: null };

describe("MeetingPage", () => {
  it("stops a live twin", async () => {
    const exchanges = stubApi(({ method }) =>
      method === "POST" ? json({ ...LIVE, desired_state: "stopped" }) : json(LIVE),
    );

    await renderInRouter(<MeetingPage meetingId="cal_2" />);
    fireEvent.click(await screen.findByRole("button", { name: "Stop the twin" }));

    expect(await screen.findByText("Stopping")).toBeTruthy();
    expect(exchanges).toContainEqual(
      expect.objectContaining({ method: "POST", path: "/v1/sessions/cal_2/stop" }),
    );
    expect(screen.queryByRole("button", { name: "Forget this meeting" })).toBeNull();
  });

  it("asks before forgetting and then erases everything", async () => {
    const exchanges = stubApi(({ method, path }) => {
      if (method === "POST") {
        return json({ meeting_id: "cal_1", stages: [] });
      }
      return path.endsWith("/debrief") ? json(MISSING) : json(SESSION);
    });

    await renderInRouter(<MeetingPage meetingId="cal_1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Forget this meeting" }));
    expect(screen.getByText("This cannot be undone.")).toBeTruthy();
    expect(exchanges.some((exchange) => exchange.method === "POST")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Forget for good" }));

    await waitFor(() =>
      expect(exchanges).toContainEqual({
        method: "POST",
        path: "/v1/sessions/cal_1/forget",
        body: { keep_record: false },
      }),
    );
  });

  it("writes a missing debrief and shows the report once it lands", async () => {
    let written = false;
    const exchanges = stubApi(({ method, path }) => {
      if (method === "POST") {
        written = true;
        return json({ meeting_id: "cal_1", status: "queued" }, 202);
      }
      if (path.endsWith("/debrief")) {
        return json(
          written ? { ...MISSING, status: "available", cached: true, report: REPORT } : MISSING,
        );
      }
      return json(SESSION);
    });

    await renderInRouter(<MeetingPage meetingId="cal_1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Write the debrief" }));

    expect(await screen.findByText("Writing, this takes a minute")).toBeTruthy();
    expect(exchanges).toContainEqual({
      method: "POST",
      path: "/v1/sessions/cal_1/debriefs",
      body: { force: false },
    });
    expect(
      await screen.findByText("Move billing to Postgres 19", {}, { timeout: 7000 }),
    ).toBeTruthy();
  }, 10000);

  it("groups the debrief and quotes its evidence", async () => {
    stubApi(({ path }) =>
      path.endsWith("/debrief")
        ? json({ status: "available", review_status: "unreviewed", cached: true, report: REPORT })
        : json(SESSION),
    );

    await renderInRouter(<MeetingPage meetingId="cal_1" />);

    expect(await screen.findByRole("heading", { name: "Decisions" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Action items" })).toBeTruthy();
    expect(screen.getByText("Rina · Friday")).toBeTruthy();
    expect(screen.getByText("Needs you")).toBeTruthy();
    expect(screen.getByText(/Rina, can you write the plan by Friday\?/)).toBeTruthy();
  });
});

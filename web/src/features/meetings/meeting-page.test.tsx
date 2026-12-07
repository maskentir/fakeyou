import { fireEvent, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { json, MEETINGS_MARKER, renderInRouter, stubApi } from "@/test-support";
import { MeetingPage } from "./meeting-page";
import { DEBRIEF_MISSING, FORGOTTEN, LIVE, SESSION } from "./session-fixtures";

describe("MeetingPage", () => {
  it("stops a live twin and shows it stopping", async () => {
    const exchanges = stubApi(({ method }) =>
      method === "POST" ? json({ ...LIVE, desired_state: "stopped" }) : json(LIVE),
    );

    await renderInRouter(<MeetingPage meetingId="cal_2" />);
    fireEvent.click(await screen.findByRole("button", { name: "Stop the twin" }));

    expect(await screen.findByText("Stopping")).toBeTruthy();
    expect(exchanges).toContainEqual(
      expect.objectContaining({ method: "POST", path: "/v1/sessions/cal_2/stop" }),
    );
    expect(screen.queryByRole("button", { name: "Stop the twin" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Forget this meeting" })).toBeNull();
  });

  it("keeps a stopped session that the worker has not picked up as stopping", async () => {
    stubApi(() => json({ ...LIVE, phase: "created", desired_state: "stopped" }));

    await renderInRouter(<MeetingPage meetingId="cal_2" />);

    expect(await screen.findByText("Stopping")).toBeTruthy();
  });

  it("sends the twin into a session that never started", async () => {
    const pending = { ...LIVE, phase: "created", desired_state: "created" } as const;
    const exchanges = stubApi(({ method }) =>
      method === "POST" ? json({ ...pending, desired_state: "joined" }) : json(pending),
    );

    await renderInRouter(<MeetingPage meetingId="cal_2" />);
    fireEvent.click(await screen.findByRole("button", { name: "Send the twin" }));

    expect(await screen.findByRole("button", { name: "Stop the twin" })).toBeTruthy();
    expect(exchanges).toContainEqual(
      expect.objectContaining({ method: "POST", path: "/v1/sessions/cal_2/join" }),
    );
  });

  it("asks before forgetting, erases everything and returns to the list", async () => {
    const exchanges = stubApi(({ method, path }) => {
      if (method === "POST") {
        return json(FORGOTTEN);
      }
      return path.endsWith("/debrief") ? json(DEBRIEF_MISSING) : json(SESSION);
    });

    await renderInRouter(<MeetingPage meetingId="cal_1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Forget this meeting" }));
    expect(document.activeElement?.textContent).toBe("Keep it");
    expect(exchanges.some((exchange) => exchange.method === "POST")).toBe(false);
    fireEvent.click(screen.getByRole("button", { name: "Forget for good" }));

    expect(await screen.findByText(MEETINGS_MARKER)).toBeTruthy();
    expect(exchanges).toContainEqual(
      expect.objectContaining({
        method: "POST",
        path: "/v1/sessions/cal_1/forget",
        body: { keep_record: false },
      }),
    );
  });

  it("stays and says what could not be erased", async () => {
    const partial = {
      ...FORGOTTEN,
      complete: false,
      stages: [
        { stage: "record", status: "removed" },
        { stage: "memory", status: "failed", detail: "memory store unreachable" },
      ],
    };
    stubApi(({ method, path }) => {
      if (method === "POST") {
        return json(partial);
      }
      return path.endsWith("/debrief") ? json(DEBRIEF_MISSING) : json(SESSION);
    });

    await renderInRouter(<MeetingPage meetingId="cal_1" />);
    fireEvent.click(await screen.findByRole("button", { name: "Forget this meeting" }));
    fireEvent.click(screen.getByRole("button", { name: "Forget for good" }));

    expect(await screen.findByText("memory: memory store unreachable")).toBeTruthy();
    expect(screen.queryByText("record: removed")).toBeNull();
    expect(screen.getByRole("button", { name: "Try forgetting again" })).toBeTruthy();
    expect(screen.queryByText(MEETINGS_MARKER)).toBeNull();
  });
});

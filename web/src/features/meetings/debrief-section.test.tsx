import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { json, renderWithQueries, stubApi } from "@/test-support";
import { DebriefSection } from "./debrief-section";
import { DEBRIEF_MISSING, REPORT } from "./session-fixtures";

const AVAILABLE = { ...DEBRIEF_MISSING, status: "available", cached: true, report: REPORT };

describe("DebriefSection", () => {
  it("writes a missing debrief and shows it once it lands", async () => {
    let written = false;
    const exchanges = stubApi(({ method }) => {
      if (method === "POST") {
        written = true;
        return json({ meeting_id: "cal_1", status: "queued" }, 202);
      }
      return json(written ? AVAILABLE : DEBRIEF_MISSING);
    });

    renderWithQueries(<DebriefSection meetingId="cal_1" pollMs={20} />);
    fireEvent.click(await screen.findByRole("button", { name: "Write the debrief" }));

    expect(await screen.findByText("Move billing to Postgres 19")).toBeTruthy();
    expect(exchanges).toContainEqual(
      expect.objectContaining({
        method: "POST",
        path: "/v1/sessions/cal_1/debriefs",
        body: { force: false },
      }),
    );
    expect(screen.queryByRole("button", { name: "Write the debrief" })).toBeNull();
  });

  it("waits for a debrief the worker is already writing instead of offering a second one", async () => {
    let reads = 0;
    stubApi(() => {
      reads += 1;
      return json(reads < 3 ? { ...DEBRIEF_MISSING, writing: true } : AVAILABLE);
    });

    renderWithQueries(<DebriefSection meetingId="cal_1" pollMs={20} />);

    expect(await screen.findByText("Writing, this takes a minute")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Write the debrief" })).toBeNull();
    expect(await screen.findByText("Move billing to Postgres 19")).toBeTruthy();
  });

  it("gives up waiting after a while and offers to try again", async () => {
    stubApi(() => json({ ...DEBRIEF_MISSING, writing: true }));

    renderWithQueries(<DebriefSection meetingId="cal_1" pollMs={10} patienceMs={60} />);

    expect(await screen.findByText(/taking longer than usual/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Write the debrief" })).toBeTruthy();
  });

  it("offers nothing to write when no recording was kept", async () => {
    stubApi(() => json({ ...DEBRIEF_MISSING, record_available: false }));

    renderWithQueries(<DebriefSection meetingId="cal_1" />);

    expect(await screen.findByText(/No recording was kept/)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Write the debrief" })).toBeNull();
  });

  it("groups the debrief and says who said each quote", async () => {
    stubApi(() => json(AVAILABLE));

    renderWithQueries(<DebriefSection meetingId="cal_1" />);

    expect(await screen.findByRole("heading", { name: "Decisions" })).toBeTruthy();
    expect(screen.getByRole("heading", { name: "Action items" })).toBeTruthy();
    expect(screen.getByText("Rina · Friday")).toBeTruthy();
    expect(screen.getByText("Needs you")).toBeTruthy();
    expect(screen.getByText(/Rina, can you write the plan by Friday\?/)).toBeTruthy();
    await waitFor(() => expect(screen.getByText(/^rina ·/)).toBeTruthy());
  });
});

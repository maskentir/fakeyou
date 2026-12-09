import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { BriefEvidenceView, BriefItemView, ChiefOfStaffBriefView } from "@/api/types.gen";
import { json, renderInRouter, stubApi } from "@/test-support";
import { ChiefOfStaffBrief } from "./chief-of-staff-brief";
import { MeetingList } from "./upcoming-page";

const EVIDENCE: BriefEvidenceView = {
  entry_id: "transcript:e1",
  quote: "the deadline is Friday",
  participant_id: "ayu",
  attribution: "recorded_label",
  source_kind: "participant",
  at: "2026-12-08T09:00:00Z",
};

function briefWith(actionItems: ChiefOfStaffBriefView["action_items"]): ChiefOfStaffBriefView {
  return {
    twin_id: "twin-1",
    meeting_id: null,
    action_items: actionItems,
    decisions: [
      {
        record_id: "d".repeat(32),
        meeting_id: "m-1",
        kind: "owner_decision",
        status: "needs_owner",
        text: "The owner must decide the deadline.",
        assignee_claim: null,
        due_text: null,
        lifecycle_state: null,
        evidence: [EVIDENCE],
      },
    ],
    open_questions: [],
    coverage: [
      {
        meeting_id: "m-1",
        twin_id: "twin-1",
        meeting_created_at: "2026-12-08T08:00:00Z",
        debrief: "available",
        record_count: 3,
        source_limitations: [],
      },
      {
        meeting_id: "m-2",
        twin_id: "twin-1",
        meeting_created_at: "2026-12-07T08:00:00Z",
        debrief: "missing",
        record_count: 0,
        source_limitations: [],
      },
    ],
    corrupt_meetings: ["m-3"],
  };
}

const OPEN_ITEM: BriefItemView = {
  record_id: "a".repeat(32),
  meeting_id: "m-1",
  kind: "action_item",
  status: "stated",
  text: "Send the checklist to the vendor.",
  assignee_claim: "Rani",
  due_text: "Friday",
  lifecycle_state: "open",
  evidence: [EVIDENCE],
};

describe("ChiefOfStaffBrief", () => {
  it("renders the sections, coverage gaps, and posts Mark done", async () => {
    let done = false;
    const exchanges = stubApi(({ method }) => {
      if (method === "POST") {
        done = true;
        return json({
          record_id: OPEN_ITEM.record_id,
          meeting_id: "m-1",
          state: "done",
          updated_by: "demo_owner",
          updated_at: "2026-12-08T10:00:00Z",
        });
      }
      return json(briefWith(done ? [] : [OPEN_ITEM]));
    });

    renderInRouter(<ChiefOfStaffBrief twinId="twin-1" />);

    expect(await screen.findByText("Send the checklist to the vendor.")).toBeTruthy();
    expect(screen.getAllByText(/the deadline is Friday/).length).toBe(2);
    expect(screen.getByText("The owner must decide the deadline.")).toBeTruthy();
    expect(screen.getByText(/No usable debrief for meeting m-2/)).toBeTruthy();
    expect(screen.getByText(/couldn't be read for m-3/)).toBeTruthy();

    fireEvent.click(await screen.findByRole("button", { name: "Mark done" }));

    await waitFor(() => expect(screen.queryByText("Send the checklist to the vendor.")).toBeNull());
    expect(exchanges.filter((exchange) => exchange.method === "GET").length).toBeGreaterThanOrEqual(
      2,
    );
    expect(exchanges).toContainEqual(
      expect.objectContaining({
        method: "POST",
        path: `/v1/sessions/m-1/action-items/${OPEN_ITEM.record_id}/state`,
        body: { state: "done" },
      }),
    );
  });

  it("opens the brief from the upcoming list selection", async () => {
    const meeting = {
      event_id: "evt_1",
      title: "Design review",
      meet_link: "https://meet.google.com/abc-defg-hij",
      starts_at: "2026-12-08T09:00:00Z",
      ends_at: "2026-12-08T10:00:00Z",
      meeting_id: "m-next",
      outcome: null,
      skipped: false,
    };
    const exchanges = stubApi(({ path }) => {
      if (path.includes("chief-of-staff-brief")) {
        return json(briefWith([OPEN_ITEM]));
      }
      return json([meeting]);
    });

    renderInRouter(<MeetingList ready twinId="twin-1" />);

    const briefButton = await screen.findByRole("button", { name: "Brief" });
    fireEvent.click(briefButton);

    expect(await screen.findByText("Send the checklist to the vendor.")).toBeTruthy();
    expect(briefButton.getAttribute("aria-expanded")).toBe("true");
    expect(
      exchanges.find((exchange) => exchange.path.includes("chief-of-staff-brief"))?.query,
    ).toEqual({ meeting_id: "m-next" });

    fireEvent.click(await screen.findByRole("button", { name: "Hide brief" }));
    await waitFor(() => expect(screen.queryByText("Send the checklist to the vendor.")).toBeNull());
  });
});

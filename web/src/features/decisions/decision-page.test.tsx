import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { json, renderInRouter, stubApi } from "@/test-support";
import { lineage, record, suggestion } from "./decision-fixtures";
import { DecisionPage, suggestionMeeting } from "./decision-page";

describe("DecisionPage", () => {
  it("accepts a suggested link on the later meeting with the revision it saw", async () => {
    let reviewed = false;
    const exchanges = stubApi(({ method, path }) => {
      if (method === "POST") {
        reviewed = true;
        return json({ meeting_id: "cal_2", suggestion_id: "sug_1", review_status: "accepted" });
      }
      if (path === "/v1/sessions") {
        return json([]);
      }
      return json(
        lineage({
          suggestions: [suggestion({ review_status: reviewed ? "accepted" : "pending" })],
        }),
      );
    });

    await renderInRouter(<DecisionPage recordId="new" />);
    expect(await screen.findByRole("heading", { name: "Suggested links" })).toBeTruthy();
    expect(screen.getByText("Earlier decision")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Accept link" }));

    await waitFor(() =>
      expect(screen.queryByRole("heading", { name: "Suggested links" })).toBeNull(),
    );
    expect(screen.getByText("You accepted this link")).toBeTruthy();
    expect(exchanges.find((exchange) => exchange.method === "POST")).toEqual({
      method: "POST",
      path: "/v1/decisions/lineage/cal_2/suggestions/sug_1",
      body: { review: "accepted", replaces: "rev_1" },
    });
  });

  it("says when nothing is linked yet", async () => {
    stubApi(({ path }) => (path === "/v1/sessions" ? json([]) : json(lineage())));

    await renderInRouter(<DecisionPage recordId="new" />);

    expect(await screen.findByText("No other decision is linked to this one yet.")).toBeTruthy();
  });

  it("files a review under the meeting of the later decision", () => {
    const later = record("new", { meeting_id: "cal_2" });

    expect(suggestionMeeting(later, suggestion())).toBe("cal_2");
    expect(
      suggestionMeeting(
        record("old", { meeting_id: "cal_1" }),
        suggestion({ later_record_id: "new", other: later }),
      ),
    ).toBe("cal_2");
  });
});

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
    expect(exchanges.find((exchange) => exchange.method === "POST")).toMatchObject({
      method: "POST",
      path: "/v1/decisions/lineage/cal_2/suggestions/sug_1",
      body: { review: "accepted", replaces: "rev_1" },
    });
  });

  it("explains a link that changed elsewhere and shows the latest ones", async () => {
    let reads = 0;
    stubApi(({ method, path }) => {
      if (method === "POST") {
        return json(
          { error: { code: "decision_lineage.revision_stale", message: "revision rev_1 is old" } },
          409,
        );
      }
      if (path === "/v1/sessions") {
        return json([]);
      }
      reads += 1;
      return json(
        lineage({ suggestions: [suggestion({ revision: reads > 1 ? "rev_2" : "rev_1" })] }),
      );
    });

    await renderInRouter(<DecisionPage recordId="new" />);
    fireEvent.click(await screen.findByRole("button", { name: "Accept link" }));

    expect(await screen.findByText(/changed elsewhere/)).toBeTruthy();
    await waitFor(() => expect(reads).toBeGreaterThan(1));
  });

  it("keeps unrelated and duplicate links out of the linked list", async () => {
    const other = record("old", { text: "Keep billing on MySQL" });
    const comparison = {
      relation_id: "rel_1",
      relationship: "potential_supersession" as const,
      direction: "incoming" as const,
      earlier_record_id: "old",
      later_record_id: "new",
      other,
      authority: "derived_candidate" as const,
      imported_at: "2026-12-08T12:00:00Z",
      method: "manual_curated" as const,
      owner_approved: false as const,
      review_status: "unreviewed" as const,
    };
    stubApi(({ path }) =>
      path === "/v1/sessions"
        ? json([])
        : json(
            lineage({
              comparisons: [
                comparison,
                {
                  ...comparison,
                  relation_id: "rel_2",
                  relationship: "no_established_relationship",
                  earlier_record_id: "other",
                },
              ],
              suggestions: [suggestion({ review_status: "accepted" })],
            }),
          ),
    );

    await renderInRouter(<DecisionPage recordId="new" />);

    expect(await screen.findByText("Curated")).toBeTruthy();
    expect(screen.queryByText("You accepted this link")).toBeNull();
    expect(screen.getByText(/1 other decision was checked and found unrelated/)).toBeTruthy();
    expect(screen.getAllByRole("heading", { name: "Move billing to Postgres" })).toHaveLength(1);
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

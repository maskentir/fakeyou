import { fireEvent, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { json, renderInRouter, stubApi } from "@/test-support";
import { DIGEST, register } from "./decision-fixtures";
import { isKind, isStatus } from "./decision-labels";
import { DecisionsPage } from "./decisions-page";

const SESSIONS = [{ meeting_id: "cal_1", title: "Weekly eng sync" }];

describe("DecisionsPage", () => {
  it("lists the register a page at a time and names each meeting", async () => {
    const exchanges = stubApi(({ path }) => {
      if (path === "/v1/sessions") {
        return json(SESSIONS);
      }
      if (path === "/v1/decisions/digest") {
        return json(DIGEST);
      }
      const later = exchanges.filter((exchange) => exchange.path === "/v1/decisions").length > 1;
      return json(later ? register(["c"]) : register(["a", "b"], { next_cursor: "page-2" }));
    });

    await renderInRouter(<DecisionsPage filters={{ kind: "action_item" }} />);
    const registerSection = await screen.findByRole("region", { name: "Register" });
    expect(await within(registerSection).findByText("Decision a")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show more" }));

    expect(await screen.findByText("Decision c")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
    expect(within(registerSection).getAllByText(/Weekly eng sync/).length).toBeGreaterThan(0);
  });

  it("points at meetings that are missing from the register", async () => {
    stubApi(({ path }) => {
      if (path === "/v1/decisions") {
        return json(
          register([], {
            meetings: [
              {
                meeting_id: "cal_1",
                debrief: "missing",
                meeting_created_at: "2026-12-08T09:00:00Z",
                record_count: 0,
                source_limitations: [],
                twin_id: "twin_1",
              },
            ],
          }),
        );
      }
      return path === "/v1/sessions" ? json(SESSIONS) : json(DIGEST);
    });

    await renderInRouter(<DecisionsPage filters={{}} />);

    expect(await screen.findByText(/One meeting is not in the register yet/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Weekly eng sync" })).toBeTruthy();
    expect(screen.getByText("Nothing recorded yet")).toBeTruthy();
  });

  it("counts the week and shows what may contradict", async () => {
    stubApi(({ path }) => {
      if (path === "/v1/decisions/digest") {
        return json(DIGEST);
      }
      return path === "/v1/sessions" ? json(SESSIONS) : json(register([]));
    });

    await renderInRouter(<DecisionsPage filters={{}} />);
    const week = await screen.findByRole("region", { name: "This week" });

    expect(within(week).getByText("Need you").previousSibling?.textContent).toBe("1");
    expect(within(week).getByText("Keep billing on MySQL")).toBeTruthy();
    expect(within(week).getAllByText("May contradict").length).toBe(2);
  });

  it("answers a question with numbered sources, or says nothing answers it", async () => {
    let answered = false;
    const exchanges = stubApi(({ path }) => {
      if (path === "/v1/decisions/ask") {
        const reply = answered
          ? {
              question: "q",
              status: "no_evidence",
              statements: [],
              records: [],
              owner_approved: false,
            }
          : {
              question: "q",
              status: "answered",
              statements: [{ text: "Billing moves to Postgres.", record_ids: ["a"] }],
              records: register(["a"]).records,
              owner_approved: false,
            };
        answered = true;
        return json(reply);
      }
      if (path === "/v1/decisions/digest") {
        return json(DIGEST);
      }
      return path === "/v1/sessions" ? json(SESSIONS) : json(register([]));
    });

    await renderInRouter(<DecisionsPage filters={{}} />);
    const box = await screen.findByRole("region", { name: "Ask your decisions" });
    fireEvent.change(within(box).getByLabelText("Question"), {
      target: { value: "  Where does billing live?  " },
    });
    fireEvent.click(within(box).getByRole("button", { name: "Ask" }));

    expect(await within(box).findByText("Billing moves to Postgres.")).toBeTruthy();
    expect(within(box).getByRole("link", { name: "1" }).getAttribute("href")).toBe("#record-a");
    expect(exchanges.find((exchange) => exchange.path === "/v1/decisions/ask")?.body).toEqual({
      question: "Where does billing live?",
    });

    fireEvent.click(within(box).getByRole("button", { name: "Ask" }));
    expect(
      await within(box).findByText("Nothing your meetings recorded answers that."),
    ).toBeTruthy();
  });

  it("keeps only known filters from the address", () => {
    expect([isKind("action_item"), isKind("rumour"), isStatus("needs_owner"), isStatus(3)]).toEqual(
      [true, false, true, false],
    );
  });
});

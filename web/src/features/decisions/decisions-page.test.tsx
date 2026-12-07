import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { json, renderInRouter, stubApi } from "@/test-support";
import { answerSummary } from "./ask-box";
import { DIGEST, register } from "./decision-fixtures";
import { isKind, isStatus } from "./decision-labels";
import { DecisionsPage } from "./decisions-page";
import { flaggedRelations } from "./digest-strip";

const SESSIONS = [{ meeting_id: "cal_1", title: "Weekly eng sync" }];
const STALE = { error: { code: "input.invalid", message: "invalid input: cursor_stale" } };

describe("DecisionsPage", () => {
  it("pages through the register with the cursor and the filters it was opened with", async () => {
    const exchanges = stubApi(({ path, query }) => {
      if (path === "/v1/sessions") {
        return json(SESSIONS);
      }
      if (path === "/v1/decisions/digest") {
        return json(DIGEST);
      }
      return json(query.cursor ? register(["c"]) : register(["a", "b"], { next_cursor: "page-2" }));
    });

    await renderInRouter(<DecisionsPage filters={{ kind: "action_item" }} />, { at: "/decisions" });
    const section = await screen.findByRole("region", { name: "Register" });
    expect(await within(section).findByText("Decision a")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Show more" }));

    expect(await screen.findByText("Decision c")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Show more" })).toBeNull();
    const pages = exchanges.filter((exchange) => exchange.path === "/v1/decisions");
    expect(pages.map((page) => page.query)).toEqual([
      { kind: "action_item", limit: "20" },
      { kind: "action_item", limit: "20", cursor: "page-2" },
    ]);
    expect(within(section).getAllByText(/Weekly eng sync/).length).toBeGreaterThan(0);
  });

  it("starts over from the top when the register changed between pages", async () => {
    let first = 0;
    stubApi(({ path, query }) => {
      if (path === "/v1/decisions") {
        if (query.cursor) {
          return json(STALE, 400);
        }
        first += 1;
        return json(register(first === 1 ? ["a"] : ["a", "fresh"], { next_cursor: "page-2" }));
      }
      return path === "/v1/sessions" ? json(SESSIONS) : json(DIGEST);
    });

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });
    fireEvent.click(await screen.findByRole("button", { name: "Show more" }));
    fireEvent.click(await screen.findByRole("button", { name: "Start from the top" }));

    expect(await screen.findByText("Decision fresh")).toBeTruthy();
    expect(screen.queryAllByRole("alert")).toHaveLength(0);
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

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });

    expect(await screen.findByText(/One meeting is not in the register yet/)).toBeTruthy();
    expect(screen.getByRole("link", { name: "Weekly eng sync" })).toBeTruthy();
    expect(screen.getByText("Nothing recorded yet")).toBeTruthy();
  });

  it("counts the last 7 days without counting a contradiction twice", async () => {
    stubApi(({ path }) => {
      if (path === "/v1/decisions/digest") {
        return json({ ...DIGEST, pending_review: DIGEST.conflicts });
      }
      return path === "/v1/sessions" ? json(SESSIONS) : json(register([]));
    });

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });
    const week = await screen.findByRole("region", { name: "Last 7 days" });

    expect(within(week).getByText("Need you").previousSibling?.textContent).toBe("1");
    expect(within(week).getByText("Other links to review").previousSibling?.textContent).toBe("0");
    expect(within(week).getByText("Keep billing on MySQL")).toBeTruthy();
    expect(flaggedRelations({ ...DIGEST, pending_review: DIGEST.conflicts })).toHaveLength(1);
  });

  it("says when the digest could not be read", async () => {
    stubApi(({ path }) => {
      if (path === "/v1/decisions/digest") {
        return json({ error: { code: "debrief.invalid", message: "unreadable record" } }, 409);
      }
      return path === "/v1/sessions" ? json(SESSIONS) : json(register([]));
    });

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });

    expect(await screen.findByText(/could not be summed up: unreadable record/)).toBeTruthy();
  });

  it("answers once per question with numbered sources and charges no repeat", async () => {
    const exchanges = stubApi(({ path, body }) => {
      if (path === "/v1/decisions/ask") {
        const asked = (body as { question: string }).question;
        return json(
          asked.includes("billing")
            ? {
                question: asked,
                status: "answered",
                statements: [{ text: "Billing moves to Postgres.", record_ids: ["a"] }],
                records: register(["a"]).records,
                owner_approved: false,
              }
            : {
                question: asked,
                status: "no_evidence",
                statements: [],
                records: [],
                owner_approved: false,
              },
        );
      }
      if (path === "/v1/decisions/digest") {
        return json(DIGEST);
      }
      return path === "/v1/sessions" ? json(SESSIONS) : json(register([]));
    });

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });
    const box = await screen.findByRole("region", { name: "Ask your decisions" });
    const input = within(box).getByLabelText("Question");
    fireEvent.change(input, { target: { value: "  Where does billing live?  " } });
    fireEvent.click(within(box).getByRole("button", { name: "Ask" }));

    expect(await within(box).findByText("Billing moves to Postgres.")).toBeTruthy();
    expect(within(box).getByRole("status").textContent).toBe("Answered from 1 source.");
    expect(within(box).getByRole("link", { name: "Source 1" }).getAttribute("href")).toBe(
      "#record-a",
    );
    expect(within(box).getByRole("button", { name: "Ask" }).hasAttribute("disabled")).toBe(true);

    fireEvent.change(input, { target: { value: "Who owns hiring?" } });
    expect(within(box).queryByText("Billing moves to Postgres.")).toBeNull();
    fireEvent.click(within(box).getByRole("button", { name: "Ask" }));

    await waitFor(() =>
      expect(within(box).getByRole("status").textContent).toBe(
        "Nothing your meetings recorded answers that.",
      ),
    );
    expect(exchanges.filter((exchange) => exchange.path === "/v1/decisions/ask")).toHaveLength(2);
    expect(exchanges.find((exchange) => exchange.path === "/v1/decisions/ask")?.body).toEqual({
      question: "Where does billing live?",
    });
  });

  it("keeps only known filters from the address", () => {
    expect([isKind("action_item"), isKind("rumour"), isStatus("needs_owner"), isStatus(3)]).toEqual(
      [true, false, true, false],
    );
    expect(answerSummary(undefined)).toBe("");
  });
});

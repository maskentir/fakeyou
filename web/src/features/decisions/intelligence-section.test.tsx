import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { type Exchange, json, renderInRouter, stubApi } from "@/test-support";
import {
  agedRecord,
  INTELLIGENCE,
  intelligenceRelation,
  record,
  register,
} from "./decision-fixtures";
import { DecisionsPage } from "./decisions-page";

const SESSIONS = [{ meeting_id: "cal_1", title: "Weekly eng sync" }];
const TWINS = [
  { twin_id: "twin_1", display_name: "Fakeyou Twin", created_at: "2026-12-01T00:00:00Z" },
];

function stubIntelligence(intelligence: typeof INTELLIGENCE = INTELLIGENCE) {
  return stubApi(({ path, query }: Exchange) => {
    if (path === "/v1/sessions") {
      return json(SESSIONS);
    }
    if (path === "/v1/twins") {
      return json(TWINS);
    }
    if (path === "/v1/decisions/intelligence") {
      return json({ ...intelligence, since: query.since ?? intelligence.since });
    }
    return json(register([]));
  });
}

describe("IntelligenceSection", () => {
  it("shows every section with totals and the grouping rule", async () => {
    stubIntelligence();

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });
    const section = await screen.findByRole("region", { name: "Decision intelligence" });

    for (const heading of [
      "Needs you",
      "Current claims",
      "Unclear",
      "Changes",
      "Conflicts",
      "Pending review",
    ]) {
      expect(within(section).getByRole("heading", { name: heading })).toBeTruthy();
    }
    expect(within(section).getAllByText("All time", { exact: false })).toHaveLength(4);
    expect(
      within(section).getByText(
        /Links group by the later meeting’s date; review states are as stored today\./,
      ),
    ).toBeTruthy();
    expect(within(section).getByText("1 total")).toBeTruthy();
    expect(
      within(section).getByText(/absence of a link is not proof two records are unrelated/),
    ).toBeTruthy();
    expect(within(section).getByText(/machine suggestions off/)).toBeTruthy();
    expect(within(section).getByText(/last 20 meetings and 200 records per meeting/)).toBeTruthy();
  });

  it("refetches with a new since when the preset changes and keeps showing all-time sections", async () => {
    const exchanges = stubIntelligence();

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });
    const section = await screen.findByRole("region", { name: "Decision intelligence" });
    fireEvent.click(within(section).getByRole("button", { name: "30 days" }));

    const calls = await screen.findAllByText("Decision a");
    expect(calls.length).toBeGreaterThan(0);
    const queries = exchanges
      .filter((exchange) => exchange.path === "/v1/decisions/intelligence")
      .map((exchange) => exchange.query);
    expect(queries).toHaveLength(2);
    const first = new Date(queries.at(0)?.since ?? "").getTime();
    const second = new Date(queries.at(1)?.since ?? "").getTime();
    expect(first - second).toBeGreaterThan(20 * 86_400_000);
    expect(second).toBeLessThanOrEqual(Date.now() - 29 * 86_400_000);
  });

  it("narrows every section to the chosen twin", async () => {
    const exchanges = stubIntelligence();

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });
    const section = await screen.findByRole("region", { name: "Decision intelligence" });
    const twin = within(section).getByLabelText("Twin", { selector: "select" });
    expect(within(section).getByRole("option", { name: "All twins" })).toBeTruthy();
    fireEvent.change(twin, { target: { value: "twin_1" } });

    await waitFor(() => {
      const calls = exchanges.filter((exchange) => exchange.path === "/v1/decisions/intelligence");
      expect(calls.length).toBeGreaterThan(1);
    });
    const twinCalls = exchanges.filter(
      (exchange) => exchange.path === "/v1/decisions/intelligence",
    );
    expect(twinCalls.at(-1)?.query.twin_id).toBe("twin_1");
  });

  it("shows ages, buckets, and replacement annotations", async () => {
    stubIntelligence();

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });
    const section = await screen.findByRole("region", { name: "Decision intelligence" });

    expect(await within(section).findByText("40 days since the meeting was created")).toBeTruthy();
    expect(within(section).getByText("31–90 days: 1")).toBeTruthy();
    expect(within(section).getByText("May be replaced by:")).toBeTruthy();
    expect(within(section).getByText("May replace:")).toBeTruthy();
    expect(within(section).getByText("Nothing here yet.")).toBeTruthy();
  });

  it("pages a truncated section without writing anything", async () => {
    const first = {
      ...INTELLIGENCE.needs_owner,
      total: 2,
      items: INTELLIGENCE.needs_owner.items.slice(0, 1),
      next_cursor: "page-2",
    };
    const second = {
      ...INTELLIGENCE.needs_owner,
      total: 2,
      items: [agedRecord("extra", { text: "Decision extra", status: "needs_owner" })],
      next_cursor: null,
    };
    const exchanges = stubApi(({ path, query }) => {
      if (path === "/v1/sessions") {
        return json(SESSIONS);
      }
      if (path === "/v1/twins") {
        return json([]);
      }
      if (path === "/v1/decisions/intelligence") {
        return json({ ...INTELLIGENCE, needs_owner: query.needs_owner_cursor ? second : first });
      }
      return json(register([]));
    });

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });
    const section = await screen.findByRole("region", { name: "Decision intelligence" });
    const needs = within(section).getByRole("heading", { name: "Needs you" }).closest("section");
    if (!needs) {
      throw new Error("needs-you section missing");
    }
    fireEvent.click(await within(needs).findByRole("button", { name: /Show 1 more/ }));

    await within(needs).findByText("Decision extra");
    expect(
      exchanges.some(
        (exchange) => exchange.method !== "GET" && exchange.path.startsWith("/v1/decisions"),
      ),
    ).toBe(false);
  });

  it("pages a truncated relation section without writing anything", async () => {
    const firstLink = intelligenceRelation("a", "c");
    const secondLink = {
      ...intelligenceRelation("old", "paged"),
      later: record("paged", { text: "Paged-in decision" }),
    };
    const first = { total_links: 2, items: [firstLink], next_cursor: "page-2" };
    const second = { total_links: 2, items: [secondLink], next_cursor: null };
    const exchanges = stubApi(({ path, query }) => {
      if (path === "/v1/sessions") {
        return json(SESSIONS);
      }
      if (path === "/v1/twins") {
        return json([]);
      }
      if (path === "/v1/decisions/intelligence") {
        return json({ ...INTELLIGENCE, changes: query.changes_cursor ? second : first });
      }
      return json(register([]));
    });

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });
    const section = await screen.findByRole("region", { name: "Decision intelligence" });
    const changes = within(section).getByRole("heading", { name: "Changes" }).closest("section");
    if (!changes) {
      throw new Error("changes section missing");
    }
    expect(within(changes).getByText("Decision a")).toBeTruthy();
    expect(within(changes).queryByText("Paged-in decision")).toBeNull();

    fireEvent.click(await within(changes).findByRole("button", { name: /Show 1 more/ }));
    await within(changes).findByText("Paged-in decision");
    expect(
      exchanges.some(
        (exchange) => exchange.method !== "GET" && exchange.path.startsWith("/v1/decisions"),
      ),
    ).toBe(false);
  });

  it("warns when the picture is incomplete", async () => {
    stubApi(({ path }) => {
      if (path === "/v1/sessions") {
        return json(SESSIONS);
      }
      if (path === "/v1/twins") {
        return json([]);
      }
      if (path === "/v1/decisions/intelligence") {
        return json({
          ...INTELLIGENCE,
          records: {
            ...INTELLIGENCE.records,
            complete: false,
            missing: 1,
            source_limitations: ["Captions only."],
          },
        });
      }
      return json(register([]));
    });

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });

    expect(await screen.findByText("This picture is incomplete.")).toBeTruthy();
    expect(screen.getByText(/1 missing/)).toBeTruthy();
    expect(screen.getByText(/Captions only\./)).toBeTruthy();
  });

  it("names meetings whose relation data is unreadable", async () => {
    stubApi(({ path }) => {
      if (path === "/v1/sessions") {
        return json([...SESSIONS, { meeting_id: "cal_2", title: "Hiring sync" }]);
      }
      if (path === "/v1/twins") {
        return json([]);
      }
      if (path === "/v1/decisions/intelligence") {
        return json({
          ...INTELLIGENCE,
          relations: {
            ...INTELLIGENCE.relations,
            suggestions_invalid: 1,
            sidecars: [
              {
                meeting_id: "cal_1",
                twin_id: "twin_1",
                curated: "available",
                suggestions: "available",
              },
              {
                meeting_id: "cal_2",
                twin_id: "twin_1",
                curated: "missing",
                suggestions: "invalid",
              },
            ],
          },
        });
      }
      return json(register([]));
    });

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });
    const section = await screen.findByRole("region", { name: "Decision intelligence" });

    expect(await within(section).findByText("This picture is incomplete.")).toBeTruthy();
    expect(
      within(section).getByRole("link", { name: "Relation data unreadable for Hiring sync" }),
    ).toBeTruthy();
  });

  it("says when intelligence could not be read", async () => {
    stubApi(({ path }) => {
      if (path === "/v1/sessions") {
        return json(SESSIONS);
      }
      if (path === "/v1/twins") {
        return json([]);
      }
      if (path === "/v1/decisions/intelligence") {
        return json({ error: { code: "debrief.invalid", message: "unreadable record" } }, 409);
      }
      return json(register([]));
    });

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });

    expect(await screen.findByText("unreadable record")).toBeTruthy();
  });

  it("badges machine suggestions and links pending items to the later record", async () => {
    stubIntelligence();

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });
    const section = await screen.findByRole("region", { name: "Decision intelligence" });

    expect(await within(section).findAllByText("Suggestion")).toHaveLength(2);
    const pending = within(section)
      .getByRole("heading", { name: "Pending review" })
      .closest("section");
    if (!pending) {
      throw new Error("pending-review section missing");
    }
    expect(within(pending).getByRole("link", { name: "Decision new" }).getAttribute("href")).toBe(
      "/decisions/new",
    );
  });

  it("keeps a needs-owner record listed with its replacement annotation", async () => {
    const annotated = {
      ...INTELLIGENCE,
      needs_owner: {
        ...INTELLIGENCE.needs_owner,
        items: [
          agedRecord("b", {
            text: "Decision b",
            status: "needs_owner",
            may_be_replaced_by_record_ids: ["c"],
          }),
        ],
      },
    };
    stubApi(({ path }) => {
      if (path === "/v1/sessions") {
        return json(SESSIONS);
      }
      if (path === "/v1/twins") {
        return json([]);
      }
      if (path === "/v1/decisions/intelligence") {
        return json(annotated);
      }
      return json(register([]));
    });

    await renderInRouter(<DecisionsPage filters={{}} />, { at: "/decisions" });
    const section = await screen.findByRole("region", { name: "Decision intelligence" });
    const needs = within(section).getByRole("heading", { name: "Needs you" }).closest("section");
    if (!needs) {
      throw new Error("needs-you section missing");
    }

    expect(await within(needs).findByText("Decision b")).toBeTruthy();
    expect(within(needs).getByText("May be replaced by:")).toBeTruthy();
  });
});

import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { MeView, OwnerModelRevisionView } from "@/api/types.gen";
import { json, renderInRouter, stubApi } from "@/test-support";
import { item, ME } from "./owner-model-fixtures";
import { groupByKind, OwnerModelPage } from "./owner-model-page";

const MODEL_PATH = "/v1/twins/twin_1/owner-model";

const TWO_TWINS: MeView = {
  ...ME,
  twins: [
    ...ME.twins,
    { twin_id: "twin_2", display_name: "Rani's backup", created_at: "2026-12-01T00:00:00Z" },
  ],
};

function world(
  proposals = [
    item("p1", {
      status: "proposed",
      source: "debrief",
      meeting_id: "cal_1",
      confidence: "leaning",
      disclosure: "owner_only",
    }),
  ],
  options: { failRevise?: boolean; me?: MeView; calendarTwinId?: string } = {},
) {
  let model = [
    item("a", { kind: "fact", topic: "Renewal" }),
    item("b", { topic: "Database", revision: 2, revision_id: "rev_b2" }),
  ];
  let histories: Record<string, OwnerModelRevisionView[]> = {
    b: [item("b", { statement: "Old" }), item("b", { revision: 2, revision_id: "rev_b2" })],
  };
  let pending = proposals;
  const exchanges = stubApi(({ method, path, body }) => {
    if (path === "/v1/me") {
      return json(options.me ?? ME);
    }
    if (path === "/v1/calendar") {
      if (options.calendarTwinId === undefined) {
        return json({ error: { code: "calendar.not_connected", message: "no calendar" } }, 404);
      }
      return json({
        auto_join: true,
        connected_at: "2026-12-01T00:00:00Z",
        last_error: null,
        last_synced_at: null,
        scopes: "",
        twin_id: options.calendarTwinId,
      });
    }
    if (method === "GET" && path.endsWith("/owner-model/proposals")) {
      return json(path.startsWith(MODEL_PATH) ? pending : []);
    }
    if (method === "GET" && path === "/v1/twins/twin_2/owner-model") {
      return json({
        twin_id: "twin_2",
        version: 1,
        items: [item("second", { statement: "Second twin item" })],
      });
    }
    if (method === "POST" && path.endsWith("/approve")) {
      const approved = pending[0];
      pending = [];
      if (approved) {
        model = [...model, { ...approved, status: "approved" }];
      }
      return json(approved);
    }
    if (method === "POST" && path.endsWith("/reject")) {
      const rejected = pending[0];
      pending = [];
      return json(rejected ? { ...rejected, status: "rejected" } : rejected);
    }
    if (method === "POST" && path === `${MODEL_PATH}/imports`) {
      const lists = body as { facts?: string[]; preferences?: string[] };
      const added: OwnerModelRevisionView[] = [];
      const skipped: { kind: string; statement: string }[] = [];
      const entries: [string, string][] = [
        ...(lists.facts ?? []).map((statement): [string, string] => ["fact", statement]),
        ...(lists.preferences ?? []).map((statement): [string, string] => [
          "preference",
          statement,
        ]),
      ];
      for (const [kind, statement] of entries) {
        if (model.some((entry) => entry.kind === kind && entry.statement === statement)) {
          skipped.push({ kind, statement });
          continue;
        }
        const created = item(`imp${added.length + 1}`, {
          kind: kind as OwnerModelRevisionView["kind"],
          topic: `imported ${kind}`,
          statement,
          source: "import",
        });
        added.push(created);
        model = [...model, created];
      }
      return json({ added, skipped });
    }
    if (method === "POST" && path === MODEL_PATH) {
      const added = item("new", body as object);
      model = [...model, added];
      return json(added, 201);
    }
    if (method === "POST" && path.endsWith("/retire")) {
      model = model.filter((entry) => !path.includes(`/items/${entry.item_id}/`));
      return json(item("b", { status: "retired" }));
    }
    if (method === "DELETE") {
      model = model.filter((entry) => !path.endsWith(`/items/${entry.item_id}`));
      return new Response(null, { status: 204 });
    }
    if (method === "POST" && path.endsWith("/revisions")) {
      if (options.failRevise) {
        return json(
          {
            error: {
              code: "owner_model.item_retired",
              message: "this item has been retired",
            },
          },
          409,
        );
      }
      const revised = model.find((entry) => path.includes(`/items/${entry.item_id}/`));
      if (revised === undefined) {
        return json({ error: { code: "x", message: "unknown item" } }, 404);
      }
      const updated = {
        ...revised,
        ...(body as object),
        revision: revised.revision + 1,
        revision_id: `rev_${revised.item_id}${revised.revision + 1}`,
      };
      model = model.map((entry) => (entry.item_id === revised.item_id ? updated : entry));
      histories = {
        ...histories,
        [revised.item_id]: [...(histories[revised.item_id] ?? [revised]), updated],
      };
      return json(updated, 201);
    }
    if (path.includes("/items/")) {
      const known = model.find((entry) => path.endsWith(`/items/${entry.item_id}`));
      return json(known ? (histories[known.item_id] ?? [known]) : []);
    }
    return json({ twin_id: "twin_1", version: model.length, items: model });
  });
  return exchanges;
}

describe("OwnerModelPage", () => {
  it("groups the model by kind with the newest version", async () => {
    world([]);

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });

    expect(await screen.findByRole("region", { name: "Positions" })).toBeTruthy();
    expect(screen.getByRole("region", { name: "Facts" })).toBeTruthy();
    expect(screen.getByText("Version 2")).toBeTruthy();
    expect(
      groupByKind([item("z", { kind: "fact" }), item("y")]).map((group) => group.kind),
    ).toEqual(["position", "fact"]);
  });

  it("approves a proposal learned in a meeting into the model", async () => {
    const exchanges = world();

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });
    const panel = (await screen.findByText("Learned from your meetings")).closest("section");
    if (panel === null) {
      throw new Error("no proposals panel");
    }
    fireEvent.click(within(panel).getByRole("button", { name: "Approve" }));

    await waitFor(() => expect(screen.queryByText("Learned from your meetings")).toBeNull());
    expect(await screen.findByText("Statement p1")).toBeTruthy();
    expect(exchanges).toContainEqual(
      expect.objectContaining({ method: "POST", path: `${MODEL_PATH}/proposals/rev_p1/approve` }),
    );
  });

  it("adds an item only for the owner", async () => {
    const exchanges = world([]);

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });
    fireEvent.click(await screen.findByRole("button", { name: "Add to the owner model" }));
    fireEvent.change(screen.getByLabelText("Topic"), { target: { value: "Hiring" } });
    fireEvent.change(screen.getByLabelText("Statement"), {
      target: { value: "Hire seniors first" },
    });
    fireEvent.click(screen.getByRole("switch", { name: "Only for me" }));
    fireEvent.click(screen.getByRole("button", { name: "Add it" }));

    expect(await screen.findByText("Hire seniors first")).toBeTruthy();
    expect(screen.getByText("Added").getAttribute("role")).toBe("status");
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("button", { name: "Add to the owner model" }),
      ),
    );
    expect(exchanges.find((exchange) => exchange.method === "POST")?.body).toEqual({
      kind: "position",
      topic: "Hiring",
      statement: "Hire seniors first",
      reason: null,
      confidence: "firm",
      disclosure: "owner_only",
      valid_at: null,
    });
  });

  it("changes an item and shows its history", async () => {
    const exchanges = world([]);

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });
    const card = (await screen.findByText("Statement b")).closest("article");
    if (card === null) {
      throw new Error("no item card");
    }
    fireEvent.click(within(card).getByRole("button", { name: "History" }));
    expect(await within(card).findByText("Old")).toBeTruthy();
    fireEvent.click(within(card).getByRole("button", { name: "Change" }));
    await waitFor(() => expect(document.activeElement).toBe(within(card).getByLabelText("Topic")));
    fireEvent.change(within(card).getByLabelText("Statement"), {
      target: { value: "Postgres unless proven otherwise" },
    });
    fireEvent.click(within(card).getByRole("button", { name: "Save the change" }));

    expect(await within(card).findByText(/Revision 3/)).toBeTruthy();
    expect(within(card).getAllByText("Postgres unless proven otherwise")).toHaveLength(2);
    expect(exchanges.find((exchange) => exchange.path.endsWith("/revisions"))?.path).toBe(
      `${MODEL_PATH}/items/b/revisions`,
    );
  });

  it("asks before retiring or forgetting", async () => {
    const exchanges = world([]);

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });
    const database = (await screen.findByText("Statement b")).closest("article");
    const renewal = screen.getByText("Statement a").closest("article");
    if (database === null || renewal === null) {
      throw new Error("missing item cards");
    }
    fireEvent.click(within(database).getByRole("button", { name: "Retire" }));
    expect(document.activeElement?.textContent).toBe("Keep it");
    fireEvent.click(within(database).getByRole("button", { name: "Retire it" }));
    await waitFor(() => expect(screen.queryByText("Statement b")).toBeNull());
    await waitFor(() =>
      expect(document.activeElement).toBe(
        screen.getByRole("button", { name: "Add to the owner model" }),
      ),
    );

    fireEvent.click(within(renewal).getByRole("button", { name: "Forget" }));
    expect(within(renewal).getByText(/cannot be undone/)).toBeTruthy();
    fireEvent.click(within(renewal).getByRole("button", { name: "Forget for good" }));
    await waitFor(() => expect(screen.queryByText("Statement a")).toBeNull());

    expect(
      exchanges.filter((exchange) => exchange.method !== "GET").map((e) => `${e.method} ${e.path}`),
    ).toEqual([`POST ${MODEL_PATH}/items/b/retire`, `DELETE ${MODEL_PATH}/items/a`]);
  });

  it("rejects a proposal and shows where an approved one would land", async () => {
    const exchanges = world();

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });
    const panel = (await screen.findByText("Learned from your meetings")).closest("section");
    if (panel === null) {
      throw new Error("no proposals panel");
    }
    expect(within(panel).getByText("Only for you")).toBeTruthy();
    fireEvent.click(within(panel).getByRole("button", { name: "Reject" }));

    await waitFor(() => expect(screen.queryByText("Learned from your meetings")).toBeNull());
    expect(screen.queryByText("Statement p1")).toBeNull();
    expect(exchanges).toContainEqual(
      expect.objectContaining({ method: "POST", path: `${MODEL_PATH}/proposals/rev_p1/reject` }),
    );
  });

  it("shows a failed change and refetches the model", async () => {
    const exchanges = world([], { failRevise: true });

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });
    const card = (await screen.findByText("Statement b")).closest("article");
    if (card === null) {
      throw new Error("no item card");
    }
    const reads = () =>
      exchanges.filter((exchange) => exchange.method === "GET" && exchange.path === MODEL_PATH)
        .length;
    const before = reads();
    fireEvent.click(within(card).getByRole("button", { name: "Change" }));
    fireEvent.change(within(card).getByLabelText("Statement"), {
      target: { value: "Too late" },
    });
    fireEvent.click(within(card).getByRole("button", { name: "Save the change" }));

    expect(await within(card).findByRole("alert")).toBeTruthy();
    expect(within(card).getByRole("alert").textContent).toContain("retired");
    await waitFor(() => expect(reads()).toBeGreaterThan(before));
  });

  it("returns focus to Change when an edit is cancelled", async () => {
    world([]);

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });
    const card = (await screen.findByText("Statement b")).closest("article");
    if (card === null) {
      throw new Error("no item card");
    }
    fireEvent.click(within(card).getByRole("button", { name: "Change" }));
    fireEvent.click(within(card).getByRole("button", { name: "Cancel" }));

    await waitFor(() =>
      expect(document.activeElement).toBe(within(card).getByRole("button", { name: "Change" })),
    );
  });

  it("defaults to the calendar twin when there are several", async () => {
    world([], { me: TWO_TWINS, calendarTwinId: "twin_2" });

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });

    expect(await screen.findByText("Second twin item")).toBeTruthy();
    expect(screen.getByLabelText("Twin")).toBeTruthy();
    expect(screen.queryByText("Statement a")).toBeNull();
  });

  it("honours an explicit twin over the calendar default", async () => {
    world([], { me: TWO_TWINS, calendarTwinId: "twin_2" });

    await renderInRouter(<OwnerModelPage twin="twin_1" />, { at: "/owner-model" });

    expect(await screen.findByText("Statement a")).toBeTruthy();
    expect(screen.queryByText("Second twin item")).toBeNull();
  });

  it("falls back to the calendar twin for an unknown twin id", async () => {
    world([], { me: TWO_TWINS, calendarTwinId: "twin_2" });

    await renderInRouter(<OwnerModelPage twin="nope" />, { at: "/owner-model" });

    expect(await screen.findByText("Second twin item")).toBeTruthy();
  });

  it("imports facts and preferences a line at a time, skipping what is held", async () => {
    const exchanges = world([]);

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });
    fireEvent.click(await screen.findByRole("button", { name: "Add many at once" }));
    fireEvent.change(screen.getByLabelText("Facts it may rely on"), {
      target: { value: "Beta ships in October\nStatement a\nBeta ships in October\n" },
    });
    fireEvent.change(screen.getByLabelText("Preferences and goals"), {
      target: { value: "Keep Fridays meeting-free" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Import the list" }));

    expect(await screen.findByText(/Added 2 items; 1 already there/)).toBeTruthy();
    expect(await screen.findByText("Beta ships in October")).toBeTruthy();
    expect(screen.getByText("Keep Fridays meeting-free")).toBeTruthy();
    expect(exchanges.find((exchange) => exchange.path === `${MODEL_PATH}/imports`)?.body).toEqual({
      facts: ["Beta ships in October", "Statement a"],
      preferences: ["Keep Fridays meeting-free"],
    });
  });

  it("loads a persona knowledge file into the boxes before importing", async () => {
    world([]);

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });
    fireEvent.click(await screen.findByRole("button", { name: "Add many at once" }));
    const file = new File(
      [
        JSON.stringify({
          twin_id: "twin_1",
          verified_facts: ["From the file"],
          goals: ["Ship the beta"],
        }),
      ],
      "persona.json",
      { type: "application/json" },
    );
    fireEvent.change(screen.getByLabelText(/persona knowledge file/), {
      target: { files: [file] },
    });

    await waitFor(() =>
      expect((screen.getByLabelText("Facts it may rely on") as HTMLTextAreaElement).value).toBe(
        "From the file",
      ),
    );
    expect((screen.getByLabelText("Preferences and goals") as HTMLTextAreaElement).value).toBe(
      "Ship the beta",
    );
  });

  it("refuses a persona knowledge file for another twin", async () => {
    world([]);

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });
    fireEvent.click(await screen.findByRole("button", { name: "Add many at once" }));
    const file = new File(
      [JSON.stringify({ twin_id: "twin_2", verified_facts: ["Nope"], goals: [] })],
      "persona.json",
      { type: "application/json" },
    );
    fireEvent.change(screen.getByLabelText(/persona knowledge file/), {
      target: { files: [file] },
    });

    expect(await screen.findByText(/belongs to twin twin_2/)).toBeTruthy();
    expect((screen.getByLabelText("Facts it may rely on") as HTMLTextAreaElement).value).toBe("");
  });

  it("keeps a typed draft when the file carries only goals", async () => {
    world([]);

    await renderInRouter(<OwnerModelPage />, { at: "/owner-model" });
    fireEvent.click(await screen.findByRole("button", { name: "Add many at once" }));
    fireEvent.change(screen.getByLabelText("Facts it may rely on"), {
      target: { value: "Typed by hand" },
    });
    const file = new File(
      [JSON.stringify({ twin_id: "twin_1", goals: ["Only a goal"] })],
      "persona.json",
      { type: "application/json" },
    );
    fireEvent.change(screen.getByLabelText(/persona knowledge file/), {
      target: { files: [file] },
    });

    await waitFor(() =>
      expect((screen.getByLabelText("Preferences and goals") as HTMLTextAreaElement).value).toBe(
        "Only a goal",
      ),
    );
    expect((screen.getByLabelText("Facts it may rely on") as HTMLTextAreaElement).value).toBe(
      "Typed by hand",
    );
  });
});

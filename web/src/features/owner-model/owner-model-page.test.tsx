import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { json, renderInRouter, stubApi } from "@/test-support";
import { item, ME } from "./owner-model-fixtures";
import { groupByKind, OwnerModelPage } from "./owner-model-page";

const MODEL_PATH = "/v1/twins/twin_1/owner-model";

function world(
  proposals = [item("p1", { status: "proposed", source: "debrief", meeting_id: "cal_1" })],
) {
  let model = [item("a", { kind: "fact", topic: "Renewal" }), item("b", { topic: "Database" })];
  let pending = proposals;
  const exchanges = stubApi(({ method, path, body }) => {
    if (path === "/v1/me") {
      return json(ME);
    }
    if (path === "/v1/calendar") {
      return json({ error: { code: "calendar.not_connected", message: "no calendar" } }, 404);
    }
    if (path === `${MODEL_PATH}/proposals`) {
      return json(pending);
    }
    if (method === "POST" && path.endsWith("/approve")) {
      const approved = pending[0];
      pending = [];
      if (approved) {
        model = [...model, { ...approved, status: "approved" }];
      }
      return json(approved);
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
      model = model.map((entry) =>
        path.includes(`/items/${entry.item_id}/`)
          ? { ...entry, ...(body as object), revision: 2 }
          : entry,
      );
      return json(model[0], 201);
    }
    if (path.includes("/items/")) {
      return json([
        item("b", { statement: "Old" }),
        item("b", { revision: 2, statement: "Statement b" }),
      ]);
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
    fireEvent.change(within(card).getByLabelText("Statement"), {
      target: { value: "Postgres unless proven otherwise" },
    });
    fireEvent.click(within(card).getByRole("button", { name: "Save the change" }));

    expect(await screen.findByText("Postgres unless proven otherwise")).toBeTruthy();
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

    fireEvent.click(within(renewal).getByRole("button", { name: "Forget" }));
    expect(within(renewal).getByText(/cannot be undone/)).toBeTruthy();
    fireEvent.click(within(renewal).getByRole("button", { name: "Forget for good" }));
    await waitFor(() => expect(screen.queryByText("Statement a")).toBeNull());

    expect(
      exchanges.filter((exchange) => exchange.method !== "GET").map((e) => `${e.method} ${e.path}`),
    ).toEqual([`POST ${MODEL_PATH}/items/b/retire`, `DELETE ${MODEL_PATH}/items/a`]);
  });
});

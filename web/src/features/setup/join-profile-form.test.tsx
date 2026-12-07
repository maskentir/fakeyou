import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { json, renderWithQueries, stubApi } from "@/test-support";
import { JoinProfileForm } from "./join-profile-form";

const MISSING = { error: { code: "twin.join_profile_missing", message: "no profile" } };

describe("JoinProfileForm", () => {
  it("starts a missing profile from the owner and saves it for the twin", async () => {
    const exchanges = stubApi(({ method, body }) =>
      method === "GET" ? json(MISSING, 404) : json(body),
    );
    const onSaved = vi.fn();

    renderWithQueries(
      <JoinProfileForm ownerId="acct_1" ownerName="Rani" twinId="twin_1" onSaved={onSaved} />,
    );
    fireEvent.change(await screen.findByLabelText("Words it should hear right"), {
      target: { value: "FakeYou, Postgres , ," },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create profile" }));

    await waitFor(() => expect(onSaved).toHaveBeenCalled());
    const saved = exchanges.find((exchange) => exchange.method === "PUT");
    expect(saved?.path).toBe("/v1/twins/twin_1/join-profile");
    expect(saved?.body).toMatchObject({
      audio: true,
      conversation: false,
      memory: true,
      persona: {
        owner_id: "acct_1",
        twin_id: "twin_1",
        display_name: "Rani's twin",
        owner_name: "Rani",
        language: "en",
        vocabulary: ["FakeYou", "Postgres"],
        ingest_transcripts: true,
        allowed_tools: ["recall_meeting_context"],
      },
    });
  });

  it("keeps the fields it does not edit and refuses an empty name", async () => {
    const stored = {
      lobby_timeout: 120,
      persona: {
        owner_id: "acct_1",
        twin_id: "twin_1",
        display_name: "Harun",
        role: "Notes",
        speaking_style: "brief",
      },
    };
    const exchanges = stubApi(({ method, body }) => (method === "GET" ? json(stored) : json(body)));

    renderWithQueries(
      <JoinProfileForm ownerId="acct_1" ownerName="Harun" twinId="twin_1" onSaved={() => {}} />,
    );
    const name = await screen.findByLabelText("Name in the meeting");
    fireEvent.change(name, { target: { value: " " } });
    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));
    expect(await screen.findByText("Give the twin a name people will see.")).toBeTruthy();

    fireEvent.change(name, { target: { value: "Harun (AI)" } });
    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));

    await waitFor(() => expect(exchanges.some((exchange) => exchange.method === "PUT")).toBe(true));
    const saved = exchanges.find((exchange) => exchange.method === "PUT");
    expect(saved?.body).toMatchObject({
      lobby_timeout: 120,
      persona: { display_name: "Harun (AI)", speaking_style: "brief" },
    });
  });
});

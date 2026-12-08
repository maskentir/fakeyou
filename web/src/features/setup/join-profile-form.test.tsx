import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { json, renderWithQueries, stubApi } from "@/test-support";
import { JoinProfileForm } from "./join-profile-form";
import type { ProfileOwner } from "./join-profile-schema";

const OWNER: ProfileOwner = {
  ownerId: "acct_1",
  ownerName: "Rani",
  twinId: "twin_1",
  twinName: "Rani's notetaker",
  language: "en",
};
const MISSING = { error: { code: "twin.join_profile_missing", message: "no profile" } };

function saved(exchanges: { method: string; body: unknown }[]) {
  return exchanges.find((exchange) => exchange.method === "PUT")?.body;
}

describe("JoinProfileForm", () => {
  it("creates a silent notetaker that remembers without needing to speak", async () => {
    const exchanges = stubApi(({ method, body }) =>
      method === "GET" ? json(MISSING, 404) : json(body),
    );

    renderWithQueries(<JoinProfileForm owner={OWNER} />);
    fireEvent.change(await screen.findByLabelText("Words it should hear right"), {
      target: { value: "FakeYou, Postgres , ," },
    });
    fireEvent.click(screen.getByRole("button", { name: "Create profile" }));

    await waitFor(() => expect(saved(exchanges)).toBeDefined());
    expect(saved(exchanges)).toMatchObject({
      twin_name: "Rani's notetaker",
      audio: true,
      conversation: false,
      memory: false,
      persona: {
        owner_id: "acct_1",
        twin_id: "twin_1",
        display_name: "Rani's notetaker",
        owner_name: "Rani",
        language: "en",
        vocabulary: ["FakeYou", "Postgres"],
        ai_disclosure: "upfront",
        ingest_transcripts: true,
        allowed_tools: [],
      },
    });
  });

  it("lets a speaking twin recall what it remembers", async () => {
    const exchanges = stubApi(({ method, body }) =>
      method === "GET" ? json(MISSING, 404) : json(body),
    );

    renderWithQueries(<JoinProfileForm owner={OWNER} />);
    fireEvent.click(await screen.findByRole("switch", { name: "Speak when addressed" }));
    fireEvent.click(screen.getByRole("button", { name: "Create profile" }));

    await waitFor(() => expect(saved(exchanges)).toBeDefined());
    expect(saved(exchanges)).toMatchObject({
      conversation: true,
      memory: true,
      persona: { ingest_transcripts: true, allowed_tools: ["recall_meeting_context"] },
    });
  });

  it("keeps the fields it does not edit and marks an empty name as invalid", async () => {
    const stored = {
      lobby_timeout: 120,
      twin_name: "Old join name",
      persona: {
        owner_id: "acct_1",
        twin_id: "twin_1",
        display_name: "Harun",
        role: "Notes",
        speaking_style: "brief",
        ai_disclosure: "when_asked",
      },
    };
    const exchanges = stubApi(({ method, body }) => (method === "GET" ? json(stored) : json(body)));

    renderWithQueries(<JoinProfileForm owner={OWNER} />);
    const name = await screen.findByLabelText("Name in the meeting");
    expect((name as HTMLInputElement).value).toBe("Old join name");
    fireEvent.change(name, { target: { value: " " } });
    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));
    expect(await screen.findByText("Give the twin a name people will see.")).toBeTruthy();
    expect(name.getAttribute("aria-invalid")).toBe("true");
    expect(name.getAttribute("aria-describedby")).toBe("display_name-error");

    fireEvent.change(name, { target: { value: "Harun (AI)" } });
    fireEvent.click(screen.getByRole("button", { name: "Save profile" }));

    await waitFor(() => expect(saved(exchanges)).toBeDefined());
    expect(saved(exchanges)).toMatchObject({
      lobby_timeout: 120,
      twin_name: "Harun (AI)",
      persona: {
        display_name: "Harun (AI)",
        speaking_style: "brief",
        ai_disclosure: "when_asked",
      },
    });
  });

  it("says when a stored profile could not be read", async () => {
    stubApi(() =>
      json({ error: { code: "twin.join_profile_stale", message: "stale profile" } }, 409),
    );

    renderWithQueries(<JoinProfileForm owner={OWNER} />);

    expect(await screen.findByText(/save it again/)).toBeTruthy();
  });

  it("keeps the persona disclosure default when saving a stale profile again", async () => {
    const exchanges = stubApi(({ method, body }) =>
      method === "GET"
        ? json({ error: { code: "twin.join_profile_stale", message: "stale profile" } }, 409)
        : json(body),
    );

    renderWithQueries(<JoinProfileForm owner={OWNER} />);
    expect(await screen.findByText(/save it again/)).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Create profile" }));

    await waitFor(() => expect(saved(exchanges)).toBeDefined());
    expect(saved(exchanges)).toMatchObject({ persona: { ai_disclosure: "when_asked" } });
  });
});

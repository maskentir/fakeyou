import { fireEvent, screen, waitFor } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { CalendarView, MeView } from "@/api/types.gen";
import { json, renderInRouter, stubApi } from "@/test-support";
import { Setup, SetupPage } from "./setup-page";

const ME: MeView = {
  account: {
    account_id: "acct_1",
    email: "rani@example.com",
    display_name: "Rani",
    is_admin: false,
    signed_in: true,
    created_at: "2026-12-07T00:00:00Z",
    last_login_at: null,
  },
  twins: [
    { twin_id: "twin_1", display_name: "Rani's notetaker", created_at: "2026-12-07T00:00:00Z" },
  ],
  meeting_language: "en",
};
const CALENDAR: CalendarView = {
  auto_join: false,
  connected_at: "2026-12-07T00:00:00Z",
  last_error: null,
  last_synced_at: null,
  scopes: "openid calendar.readonly",
  twin_id: null,
};
const PROFILE = {
  persona: {
    owner_id: "acct_1",
    twin_id: "twin_1",
    display_name: "Rani's notetaker",
    role: "Notes",
  },
};
const MISSING = { error: { code: "twin.join_profile_missing", message: "no profile" } };

describe("Setup", () => {
  it("keeps auto-join off until the twin has a profile", async () => {
    stubApi(() => json(MISSING, 404));

    await renderInRouter(<Setup me={ME} calendar={CALENDAR} />);

    expect(await screen.findByText(/save its profile first/)).toBeTruthy();
    expect(screen.getByRole("switch", { name: /Send the twin/ }).hasAttribute("disabled")).toBe(
      true,
    );
  });

  it("turns auto-join on for the picked twin", async () => {
    let calendar = CALENDAR;
    const exchanges = stubApi(({ method, path, body }) => {
      if (path === "/v1/me") {
        return json(ME);
      }
      if (path === "/v1/calendar") {
        calendar = method === "PUT" ? { ...calendar, ...(body as object) } : calendar;
        return json(calendar);
      }
      return json(PROFILE);
    });

    await renderInRouter(<SetupPage />);
    const toggle = await screen.findByRole("switch", { name: /Send the twin/ });
    await waitFor(() => expect(toggle.hasAttribute("disabled")).toBe(false));
    fireEvent.click(toggle);

    expect(await screen.findByText(/Your twin is on duty/)).toBeTruthy();
    expect(exchanges.find((exchange) => exchange.method === "PUT")?.body).toEqual({
      auto_join: true,
      twin_id: "twin_1",
    });
  });

  it("creates the first twin and picks it", async () => {
    const exchanges = stubApi(({ method, path }) => {
      if (path === "/v1/twins" && method === "POST") {
        return json({
          twin_id: "twin_new",
          display_name: "Rani's twin",
          created_at: "2026-12-07T00:00:00Z",
        });
      }
      return json(MISSING, 404);
    });

    await renderInRouter(<Setup me={{ ...ME, twins: [] }} calendar={CALENDAR} />);
    fireEvent.click(await screen.findByRole("button", { name: "Create twin" }));

    await waitFor(() =>
      expect(exchanges.find((exchange) => exchange.method === "POST")?.body).toEqual({
        display_name: "Rani's twin",
      }),
    );
  });
});

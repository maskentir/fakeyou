import { fireEvent, screen, waitFor, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { MeView, UsageView } from "@/api/types.gen";
import { json, renderInRouter, stubApi } from "@/test-support";
import { ADMIN_ME, account, ME, REPORT, token, twin, USAGE } from "./settings-fixtures";
import { formatSeconds, reasonLabel } from "./settings-labels";
import { SettingsPage } from "./settings-page";

function world(me: MeView = ME, usage: UsageView = USAGE) {
  let twins = [twin("twin_1", { display_name: "Rani's notetaker" }), twin("twin_2")];
  let tokens = [token("tok_1", { name: "Laptop CLI" })];
  let accounts = [
    account("acct_1", { email: "rani@example.com", display_name: "Rani", is_admin: true }),
    account("acct_2", { display_name: "Bima" }),
  ];
  const exchanges = stubApi(({ method, path, body, query }) => {
    if (path === "/v1/me") {
      return json(me);
    }
    if (path === "/v1/me/usage") {
      return json(usage);
    }
    if (path === "/v1/me/credentials" && method === "DELETE") {
      return new Response(null, { status: 204 });
    }
    if (path === "/v1/calendar") {
      return json({ error: { code: "calendar.not_connected", message: "no calendar" } }, 404);
    }
    if (path === "/v1/twins" && method === "GET") {
      return json(twins);
    }
    if (path === "/v1/twins" && method === "POST") {
      const created = twin("twin_new", body as object);
      twins = [...twins, created];
      return json(created, 201);
    }
    if (method === "DELETE" && path.startsWith("/v1/twins/")) {
      const retired = twins.find((entry) => path === `/v1/twins/${entry.twin_id}`);
      twins = twins.filter((entry) => entry !== retired);
      return json(retired);
    }
    if (path === "/v1/tokens" && method === "GET") {
      return json(tokens);
    }
    if (path === "/v1/tokens" && method === "POST") {
      const issued = token("tok_new", body as object);
      tokens = [...tokens, issued];
      return json({ token: issued, secret: "fyt_secret_once" }, 201);
    }
    if (method === "DELETE" && path.startsWith("/v1/tokens/")) {
      tokens = tokens.map((entry) =>
        path === `/v1/tokens/${entry.token_id}`
          ? { ...entry, revoked_at: "2026-12-08T10:00:00Z" }
          : entry,
      );
      return json(tokens.find((entry) => path === `/v1/tokens/${entry.token_id}`));
    }
    if (path === "/v1/reliability/joins") {
      return json({ ...REPORT, days: Number(query.days ?? 7) });
    }
    if (path === "/v1/admin/accounts" && method === "GET") {
      return json(accounts);
    }
    if (path === "/v1/admin/accounts" && method === "POST") {
      const created = account("acct_new", body as object);
      accounts = [...accounts, created];
      return json(
        {
          account: created,
          invite_url: "http://web.test/v1/auth/google/start?invite=once",
          expires_at: "2026-12-15T00:00:00Z",
        },
        201,
      );
    }
    if (method === "PUT" && path.endsWith("/admin")) {
      accounts = accounts.map((entry) =>
        path === `/v1/admin/accounts/${entry.account_id}/admin`
          ? { ...entry, is_admin: (body as { is_admin: boolean }).is_admin }
          : entry,
      );
      return json(accounts.find((entry) => path.includes(entry.account_id)));
    }
    return json({ error: { code: "test.unexpected", message: `${method} ${path}` } }, 404);
  });
  return exchanges;
}

function panel(name: string): Promise<HTMLElement> {
  return screen.findByRole("heading", { name }).then((heading) => {
    const section = heading.closest("section");
    if (section === null) {
      throw new Error(`no panel for ${name}`);
    }
    return section;
  });
}

describe("SettingsPage", () => {
  it("creates and retires twins, asking first", async () => {
    const exchanges = world();

    await renderInRouter(<SettingsPage />, { at: "/settings" });
    const twins = await panel("Your twins");
    expect(await within(twins).findByText("Twin twin_2")).toBeTruthy();

    fireEvent.change(within(twins).getByLabelText("New twin"), {
      target: { value: " Sales twin " },
    });
    fireEvent.click(within(twins).getByRole("button", { name: "Create twin" }));
    expect(await within(twins).findByText("Sales twin")).toBeTruthy();
    expect(
      exchanges.find((exchange) => exchange.path === "/v1/twins" && exchange.method === "POST")
        ?.body,
    ).toEqual({
      display_name: "Sales twin",
    });

    const row = within(twins).getByText("Twin twin_2").closest("li");
    if (row === null) {
      throw new Error("no twin row");
    }
    fireEvent.click(within(row).getByRole("button", { name: "Retire" }));
    expect(document.activeElement?.textContent).toBe("Keep it");
    fireEvent.click(within(row).getByRole("button", { name: "Retire it" }));
    await waitFor(() => expect(within(twins).queryByText("Twin twin_2")).toBeNull());
    expect(exchanges).toContainEqual(
      expect.objectContaining({ method: "DELETE", path: "/v1/twins/twin_2" }),
    );
    await waitFor(() =>
      expect(document.activeElement).toBe(
        within(twins).getByRole("heading", { name: "Your twins" }),
      ),
    );
  });

  it("issues a token, shows its secret once and revokes after asking", async () => {
    const exchanges = world();

    await renderInRouter(<SettingsPage />, { at: "/settings" });
    const tokens = await panel("Personal tokens");
    fireEvent.change(within(tokens).getByLabelText("New token"), {
      target: { value: "CI runner" },
    });
    fireEvent.click(within(tokens).getByRole("button", { name: "Issue token" }));

    const secret = await within(tokens).findByLabelText("Secret for CI runner");
    expect((secret as HTMLInputElement).value).toBe("fyt_secret_once");
    expect(
      exchanges.find((exchange) => exchange.path === "/v1/tokens" && exchange.method === "POST")
        ?.body,
    ).toEqual({
      name: "CI runner",
    });
    fireEvent.click(within(tokens).getByRole("button", { name: "I have saved it" }));
    expect(within(tokens).queryByDisplayValue("fyt_secret_once")).toBeNull();

    const row = within(tokens).getByText("Laptop CLI").closest("li");
    if (row === null) {
      throw new Error("no token row");
    }
    fireEvent.click(within(row).getByRole("button", { name: "Revoke" }));
    fireEvent.click(within(row).getByRole("button", { name: "Keep it" }));
    await waitFor(() =>
      expect(document.activeElement).toBe(within(row).getByRole("button", { name: "Revoke" })),
    );
    expect(exchanges.some((exchange) => exchange.method === "DELETE")).toBe(false);
    fireEvent.click(within(row).getByRole("button", { name: "Revoke" }));
    fireEvent.click(within(row).getByRole("button", { name: "Revoke it" }));
    expect(await within(row).findByText("Revoked")).toBeTruthy();
    expect(exchanges).toContainEqual(
      expect.objectContaining({ method: "DELETE", path: "/v1/tokens/tok_1" }),
    );
  });

  it("shows today's usage against the limits, and admins as unmetered", async () => {
    world();

    await renderInRouter(<SettingsPage />, { at: "/settings" });
    const usage = await panel("Today's usage");
    expect(await within(usage).findByText("2 of 5")).toBeTruthy();
    const bar = within(usage).getByRole("progressbar", { name: "Meetings" });
    expect(bar.getAttribute("aria-valuenow")).toBe("2");
    expect(bar.getAttribute("aria-valuemax")).toBe("5");
    expect(
      within(usage)
        .getByRole("progressbar", { name: "Re-embeddings" })
        .getAttribute("aria-valuenow"),
    ).toBe("3");
  });

  it("says admin accounts are not metered", async () => {
    world(ADMIN_ME, { ...USAGE, limited: false });

    await renderInRouter(<SettingsPage />, { at: "/settings" });
    const usage = await panel("Today's usage");
    expect(await within(usage).findByText(/not metered/)).toBeTruthy();
    expect(within(usage).queryByRole("progressbar")).toBeNull();
  });

  it("reports join reliability for the window picked", async () => {
    const exchanges = world();

    await renderInRouter(<SettingsPage />, { at: "/settings" });
    const joins = await panel("Join reliability");
    expect(await within(joins).findByText("80% let in")).toBeTruthy();
    expect(within(joins).getByText(/usually 42s/)).toBeTruthy();
    expect(within(joins).getByText(/2m 5s/)).toBeTruthy();
    expect(within(joins).getByText("Host did not let it in")).toBeTruthy();
    expect(within(joins).getByText("something new")).toBeTruthy();

    fireEvent.click(within(joins).getByRole("button", { name: "30 days" }));
    await waitFor(() =>
      expect(
        exchanges.some(
          (exchange) => exchange.path === "/v1/reliability/joins" && exchange.query.days === "30",
        ),
      ).toBe(true),
    );
  });

  it("revokes everything only after asking", async () => {
    const exchanges = world();

    await renderInRouter(<SettingsPage />, { at: "/settings" });
    const danger = await panel("Revoke everything");
    fireEvent.click(within(danger).getByRole("button", { name: "Revoke everything" }));
    expect(within(danger).getByText(/gone at once/)).toBeTruthy();
    expect(exchanges.some((exchange) => exchange.path === "/v1/me/credentials")).toBe(false);
    fireEvent.click(
      within(danger).getAllByRole("button", { name: "Revoke everything" })[0] as HTMLElement,
    );
    await waitFor(() =>
      expect(
        exchanges.some(
          (exchange) => exchange.method === "DELETE" && exchange.path === "/v1/me/credentials",
        ),
      ).toBe(true),
    );
  });

  it("keeps account administration away from non-admins", async () => {
    const exchanges = world();

    await renderInRouter(<SettingsPage />, { at: "/settings" });
    await panel("Your twins");
    expect(screen.queryByRole("heading", { name: "Accounts" })).toBeNull();
    expect(exchanges.some((exchange) => exchange.path.startsWith("/v1/admin/"))).toBe(false);
  });

  it("invites an account and flips the admin flag", async () => {
    const exchanges = world(ADMIN_ME);

    await renderInRouter(<SettingsPage />, { at: "/settings" });
    const accounts = await panel("Accounts");
    expect(await within(accounts).findByText("Bima")).toBeTruthy();

    const bima = within(accounts).getByText("Bima").closest("li");
    if (bima === null) {
      throw new Error("no account row");
    }
    fireEvent.click(within(bima).getByRole("switch", { name: "Admin" }));
    await waitFor(() =>
      expect(
        exchanges.some(
          (exchange) =>
            exchange.method === "PUT" && exchange.path === "/v1/admin/accounts/acct_2/admin",
        ),
      ).toBe(true),
    );
    expect(exchanges.find((exchange) => exchange.method === "PUT")?.body).toEqual({
      is_admin: true,
    });

    fireEvent.change(within(accounts).getByLabelText("Email"), {
      target: { value: "cto@example.com" },
    });
    fireEvent.change(within(accounts).getByLabelText("Name"), { target: { value: "Citra" } });
    fireEvent.click(within(accounts).getByRole("button", { name: "Send the invite" }));
    const link = await within(accounts).findByLabelText("Invite for cto@example.com");
    expect((link as HTMLInputElement).value).toContain("invite=once");
    expect(
      exchanges.find(
        (exchange) => exchange.method === "POST" && exchange.path === "/v1/admin/accounts",
      )?.body,
    ).toEqual({ email: "cto@example.com", display_name: "Citra", is_admin: false });
  });

  it("labels reasons and formats durations", () => {
    expect(reasonLabel("lobby_timeout_reached")).toBe("Nobody let it in in time");
    expect(reasonLabel("a_new_reason")).toBe("a new reason");
    expect(formatSeconds(59)).toBe("59s");
    expect(formatSeconds(60)).toBe("1m");
    expect(formatSeconds(125)).toBe("2m 5s");
    expect(formatSeconds(89.6)).toBe("1m 30s");
  });
});

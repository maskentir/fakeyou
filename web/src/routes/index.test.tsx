import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { Account, SIGN_IN_PATH, SignIn } from "./index";

describe("home", () => {
  it("sends a signed-out visitor to Google sign-in", () => {
    render(<SignIn />);

    expect(screen.getByRole("link", { name: "Sign in with Google" }).getAttribute("href")).toBe(
      SIGN_IN_PATH,
    );
  });

  it("lists the signed-in account's twins", () => {
    const me = {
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
    };

    render(
      <QueryClientProvider client={new QueryClient()}>
        <Account me={me} />
      </QueryClientProvider>,
    );

    expect(screen.getByRole("heading", { name: "Rani" })).toBeTruthy();
    expect(screen.getByText("Rani's notetaker")).toBeTruthy();
  });
});

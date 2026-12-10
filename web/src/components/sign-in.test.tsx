import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { SignIn } from "./sign-in";

describe("SignIn", () => {
  afterEach(() => {
    window.history.replaceState({}, "", "/");
  });

  it("shows an alert when the callback bounced back with auth_error", () => {
    window.history.replaceState({}, "", "/?auth_error=auth.google_failed");

    render(<SignIn />);

    expect(screen.getByRole("alert")).toBeTruthy();
    expect(screen.getByRole("link", { name: "Sign in with Google" })).toBeTruthy();
  });

  it("shows no alert without the error param", () => {
    render(<SignIn />);

    expect(screen.queryByRole("alert")).toBeNull();
  });
});

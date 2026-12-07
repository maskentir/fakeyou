import { describe, expect, it, vi } from "vitest";
import { meQueryKey } from "@/api/@tanstack/react-query.gen";
import { ApiError } from "@/lib/api-error";
import { testQueryClient } from "@/test-support";
import { signOutOnExpiry } from "./router";

const EXPIRED = new ApiError(401, "api.unauthorized", "sign in");

describe("signOutOnExpiry", () => {
  it("rereads the account when any other call finds the session gone", () => {
    const queryClient = testQueryClient();
    const reset = vi.spyOn(queryClient, "resetQueries").mockResolvedValue();

    signOutOnExpiry(queryClient)(EXPIRED, ["readCalendar"]);
    signOutOnExpiry(queryClient)(EXPIRED);

    expect(reset).toHaveBeenCalledTimes(2);
    expect(reset).toHaveBeenCalledWith({ queryKey: meQueryKey() });
  });

  it("leaves the account query and other errors alone", () => {
    const queryClient = testQueryClient();
    const reset = vi.spyOn(queryClient, "resetQueries").mockResolvedValue();

    signOutOnExpiry(queryClient)(EXPIRED, meQueryKey());
    signOutOnExpiry(queryClient)(new ApiError(500, "internal", "boom"), ["readCalendar"]);

    expect(reset).not.toHaveBeenCalled();
  });
});

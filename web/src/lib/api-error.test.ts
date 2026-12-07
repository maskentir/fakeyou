import { describe, expect, it } from "vitest";
import { ApiError } from "./api-error";

describe("ApiError", () => {
  it("reads the API's error envelope and its status", () => {
    const body = { error: { code: "api.unauthorized", message: "sign in first" } };

    const error = ApiError.from(body, new Response(null, { status: 401 }));

    expect([error.status, error.code, error.message, error.signedOut]).toEqual([
      401,
      "api.unauthorized",
      "sign in first",
      true,
    ]);
  });

  it("names a request that never reached the API", () => {
    const error = ApiError.from(undefined, undefined);

    expect([error.status, error.code, error.signedOut]).toEqual([0, "network.unreachable", false]);
  });
});

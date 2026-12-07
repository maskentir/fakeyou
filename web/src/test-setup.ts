import { cleanup } from "@testing-library/react";
import { afterEach, vi } from "vitest";
import { client } from "@/api/client.gen";
import { ApiError } from "@/lib/api-error";

class SilentResizeObserver {
  observe() {}
  unobserve() {}
  disconnect() {}
}

globalThis.ResizeObserver ??= SilentResizeObserver;
client.setConfig({ baseUrl: "http://web.test" });
client.interceptors.error.use((body, response) => ApiError.from(body, response));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

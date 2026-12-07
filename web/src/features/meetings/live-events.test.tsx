import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { sessionEventsPath, useSessionEvents } from "./live-events";

class FakeEventSource {
  static opened: FakeEventSource[] = [];
  readonly listeners = new Map<string, (() => void)[]>();
  closed = false;

  constructor(readonly url: string) {
    FakeEventSource.opened.push(this);
  }

  addEventListener(name: string, listener: () => void) {
    this.listeners.set(name, [...(this.listeners.get(name) ?? []), listener]);
  }

  emit(name: string) {
    for (const listener of this.listeners.get(name) ?? []) {
      listener();
    }
  }

  close() {
    this.closed = true;
  }
}

describe("useSessionEvents", () => {
  it("refreshes the session on every phase change and closes when it ends", () => {
    vi.stubGlobal("EventSource", FakeEventSource);
    const queryClient = new QueryClient();
    const invalidate = vi.spyOn(queryClient, "invalidateQueries").mockResolvedValue();
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
    );

    const { unmount } = renderHook(() => useSessionEvents("cal 2", true), { wrapper });
    const source = FakeEventSource.opened.at(-1);
    source?.emit("phase_changed");
    source?.emit("session_ended");

    expect(source?.url).toBe(sessionEventsPath("cal 2"));
    expect(source?.url).toBe("/v1/sessions/cal%202/events");
    expect(invalidate).toHaveBeenCalledTimes(4);
    expect(source?.closed).toBe(true);
    unmount();
  });

  it("opens nothing for a meeting that is over", () => {
    vi.stubGlobal("EventSource", FakeEventSource);
    const before = FakeEventSource.opened.length;
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={new QueryClient()}>{children}</QueryClientProvider>
    );

    renderHook(() => useSessionEvents("cal_1", false), { wrapper });

    expect(FakeEventSource.opened.length).toBe(before);
  });
});

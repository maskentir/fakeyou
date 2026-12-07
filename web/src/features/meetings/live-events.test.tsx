import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { sessionEventsPath, useSessionEvents } from "./live-events";

class FakeEventSource {
  static readonly CLOSED = 2;
  static opened: FakeEventSource[] = [];
  readonly listeners = new Map<string, (() => void)[]>();
  onerror: (() => void) | null = null;
  readyState = 1;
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

function watch(meetingId: string, enabled: boolean) {
  vi.stubGlobal("EventSource", FakeEventSource);
  const queryClient = new QueryClient();
  const invalidate = vi.spyOn(queryClient, "invalidateQueries").mockResolvedValue();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
  const hook = renderHook(({ on }) => useSessionEvents(meetingId, on), {
    wrapper,
    initialProps: { on: enabled },
  });
  return { hook, invalidate, source: () => FakeEventSource.opened.at(-1) };
}

describe("useSessionEvents", () => {
  it("refreshes on every phase, fault and end, and closes when the session ends", () => {
    const { invalidate, source } = watch("cal 2", true);

    source()?.emit("phase_changed");
    source()?.emit("fault");
    source()?.emit("session_ended");

    expect(source()?.url).toBe(sessionEventsPath("cal 2"));
    expect(source()?.url).toBe("/v1/sessions/cal%202/events");
    expect(invalidate).toHaveBeenCalledTimes(6);
    expect(source()?.closed).toBe(true);
  });

  it("refreshes once more when the browser gives up on the stream", () => {
    const { invalidate, source } = watch("cal_2", true);
    const stream = source();
    if (stream === undefined) {
      throw new Error("no stream opened");
    }

    stream.onerror?.();
    stream.readyState = FakeEventSource.CLOSED;
    stream.onerror?.();

    expect(invalidate).toHaveBeenCalledTimes(2);
  });

  it("closes the stream when the meeting stops being live and opens none for a finished one", () => {
    const { hook, source } = watch("cal_2", true);
    const stream = source();

    hook.rerender({ on: false });
    const before = FakeEventSource.opened.length;
    watch("cal_1", false);

    expect(stream?.closed).toBe(true);
    expect(FakeEventSource.opened.length).toBe(before);
  });
});

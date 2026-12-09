import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { describe, expect, it, vi } from "vitest";
import { sessionEventsPath, speakerLabel, useSessionEvents } from "./live-events";

class FakeEventSource {
  static readonly CLOSED = 2;
  static opened: FakeEventSource[] = [];
  readonly listeners = new Map<string, ((event: MessageEvent) => void)[]>();
  onerror: (() => void) | null = null;
  readyState = 1;
  closed = false;

  constructor(readonly url: string) {
    FakeEventSource.opened.push(this);
  }

  addEventListener(name: string, listener: (event: MessageEvent) => void) {
    this.listeners.set(name, [...(this.listeners.get(name) ?? []), listener]);
  }

  emit(name: string, data = "", lastEventId = "") {
    for (const listener of this.listeners.get(name) ?? []) {
      listener({ data, lastEventId } as MessageEvent);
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
    const { hook, invalidate, source } = watch("cal_2", true);
    const stream = source();
    if (stream === undefined) {
      throw new Error("no stream opened");
    }

    act(() => stream.emit("twin.speech_started"));
    act(() => stream.onerror?.());
    expect(hook.result.current.twinSpeaking).toBe(true);
    stream.readyState = FakeEventSource.CLOSED;
    act(() => stream.onerror?.());

    expect(invalidate).toHaveBeenCalledTimes(2);
    expect(hook.result.current.twinSpeaking).toBe(false);
  });

  it("collects transcript finals and twin speech, merging one reply's sentences", () => {
    const { hook, source } = watch("cal_2", true);
    const stream = source();
    if (stream === undefined) {
      throw new Error("no stream opened");
    }
    const final = JSON.stringify({
      transcript_id: "final-1",
      participant_id: "speaker-a",
      speaker: "Harun",
      text: "When does beta ship?",
    });
    act(() => stream.emit("transcript.final", final, "10-0"));
    act(() => stream.emit("transcript.final", final, "10-0"));
    act(() => stream.emit("twin.speech_started", "{}", "11-0"));
    expect(hook.result.current.twinSpeaking).toBe(true);
    act(() =>
      stream.emit(
        "twin.speech_finished",
        JSON.stringify({ transcript_id: "final-1", sentence_index: "0", text: "In October." }),
        "12-0",
      ),
    );
    act(() => stream.emit("twin.speech_started", "{}", "13-0"));
    act(() =>
      stream.emit(
        "twin.speech_finished",
        JSON.stringify({ transcript_id: "final-1", sentence_index: "1", text: "On the 14th." }),
        "14-0",
      ),
    );

    expect(hook.result.current.twinSpeaking).toBe(false);
    expect(hook.result.current.lines).toEqual([
      {
        key: "final:final-1",
        speaker: "Harun",
        text: "When does beta ship?",
        twin: false,
        group: null,
      },
      {
        key: "12-0",
        speaker: "Your twin",
        text: "In October. On the 14th.",
        twin: true,
        group: "final-1",
      },
    ]);
  });

  it("stops calling the twin speaking when the session ends and dedupes finals by transcript", () => {
    const { hook, source } = watch("cal_2", true);
    const stream = source();
    if (stream === undefined) {
      throw new Error("no stream opened");
    }
    const final = JSON.stringify({
      transcript_id: "final-1",
      participant_id: "speaker-a",
      text: "Again?",
    });
    act(() => stream.emit("transcript.final", final, "10-0"));
    act(() => stream.emit("transcript.final", final, "11-0"));
    act(() => stream.emit("twin.speech_started", "{}", "12-0"));
    expect(hook.result.current.twinSpeaking).toBe(true);
    act(() => stream.emit("session_ended", "{}", "13-0"));

    expect(hook.result.current.lines).toHaveLength(1);
    expect(hook.result.current.twinSpeaking).toBe(false);
  });

  it("labels speakers the way the server names them", () => {
    expect(speakerLabel("speaker-b", null)).toBe("Speaker B");
    expect(speakerLabel("speaker-b", "Harun")).toBe("Harun");
    expect(speakerLabel("unknown", null)).toBe("Unknown speaker");
    expect(speakerLabel(null, null)).toBe("Unknown speaker");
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

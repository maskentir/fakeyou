import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { listSessionsQueryKey, readSessionQueryKey } from "@/api/@tanstack/react-query.gen";

export const SESSION_EVENTS = ["phase_changed", "session_ended", "fault"] as const;
export const LIVE_REFRESH_MS = 10_000;
const MAX_LIVE_LINES = 300;
const MAX_SEEN_EVENTS = 2000;

export type LiveLine = {
  key: string;
  speaker: string;
  text: string;
  twin: boolean;
  group: string | null;
};

export type LiveTranscript = {
  lines: LiveLine[];
  twinSpeaking: boolean;
};

type EventFields = Record<string, unknown>;

function textField(fields: EventFields, name: string): string | null {
  const value = fields[name];
  return typeof value === "string" && value.trim() !== "" ? value : null;
}

export function speakerLabel(participantId: string | null, claim: string | null): string {
  if (claim !== null) {
    return claim;
  }
  if (participantId === null || participantId === "unknown") {
    return "Unknown speaker";
  }
  const voice = /^speaker-([a-z])$/.exec(participantId);
  if (voice?.[1] !== undefined) {
    return `Speaker ${voice[1].toUpperCase()}`;
  }
  return participantId;
}

function parseFields(data: string): EventFields | null {
  try {
    const parsed: unknown = JSON.parse(data);
    return typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)
      ? (parsed as EventFields)
      : null;
  } catch {
    return null;
  }
}

function appendLine(lines: LiveLine[], line: LiveLine): LiveLine[] {
  const last = lines.at(-1);
  if (line.twin && line.group !== null && last?.twin && last.group === line.group) {
    return [...lines.slice(0, -1), { ...last, text: `${last.text} ${line.text}` }];
  }
  return [...lines, line].slice(-MAX_LIVE_LINES);
}

export function sessionEventsPath(meetingId: string): string {
  return `/v1/sessions/${encodeURIComponent(meetingId)}/events`;
}

export function useSessionEvents(meetingId: string, enabled: boolean): LiveTranscript {
  const queryClient = useQueryClient();
  const [lines, setLines] = useState<LiveLine[]>([]);
  const [twinSpeaking, setTwinSpeaking] = useState(false);
  const seen = useRef(new Set<string>());
  useEffect(() => {
    if (!enabled || typeof EventSource === "undefined") {
      return;
    }
    const source = new EventSource(sessionEventsPath(meetingId));
    const refresh = () => {
      void queryClient.invalidateQueries({
        queryKey: readSessionQueryKey({ path: { meeting_id: meetingId } }),
      });
      void queryClient.invalidateQueries({ queryKey: listSessionsQueryKey() });
    };
    for (const name of SESSION_EVENTS) {
      source.addEventListener(name, refresh);
    }
    const firstSeen = (key: string | null): boolean => {
      if (key === null) {
        return true;
      }
      if (seen.current.has(key)) {
        return false;
      }
      if (seen.current.size >= MAX_SEEN_EVENTS) {
        seen.current = new Set([...seen.current].slice(-MAX_SEEN_EVENTS / 2));
      }
      seen.current.add(key);
      return true;
    };
    source.addEventListener("transcript.final", (event) => {
      const fields = parseFields(event.data);
      const text = fields === null ? null : textField(fields, "text");
      if (fields === null || text === null) {
        return;
      }
      const transcriptId = textField(fields, "transcript_id");
      const key = transcriptId === null ? event.lastEventId : `final:${transcriptId}`;
      if (!firstSeen(key === "" ? null : key)) {
        return;
      }
      setLines((current) =>
        appendLine(current, {
          key: key ?? `final-${current.length}`,
          speaker: speakerLabel(textField(fields, "participant_id"), textField(fields, "speaker")),
          text,
          twin: false,
          group: null,
        }),
      );
    });
    source.addEventListener("twin.speech_started", () => setTwinSpeaking(true));
    source.addEventListener("twin.speech_finished", (event) => {
      setTwinSpeaking(false);
      const fields = parseFields(event.data);
      const text = fields === null ? null : textField(fields, "text");
      if (fields === null || text === null) {
        return;
      }
      const group = textField(fields, "transcript_id");
      const key =
        event.lastEventId ||
        (group === null ? null : `twin:${group}:${textField(fields, "sentence_index") ?? ""}`);
      if (!firstSeen(key === "" ? null : key)) {
        return;
      }
      setLines((current) =>
        appendLine(current, {
          key: key ?? `twin-${current.length}`,
          speaker: "Your twin",
          text,
          twin: true,
          group,
        }),
      );
    });
    source.addEventListener("session_ended", () => {
      setTwinSpeaking(false);
      source.close();
    });
    source.onerror = () => {
      if (source.readyState === EventSource.CLOSED) {
        setTwinSpeaking(false);
        refresh();
      }
    };
    return () => {
      source.close();
      setTwinSpeaking(false);
    };
  }, [meetingId, enabled, queryClient]);
  return { lines, twinSpeaking };
}

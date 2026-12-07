import type { SessionView } from "@/api/types.gen";

type Phase = SessionView["phase"];
type Ending = NonNullable<SessionView["terminal_reason"]>;

const PHASES: Record<Phase, string> = {
  created: "Waiting to start",
  joining: "Joining",
  lobby: "In the lobby",
  admitted: "Let in",
  active: "In the meeting",
  leaving: "Leaving",
  ended: "Ended",
  failed: "Failed",
};

const ENDINGS: Record<Ending, string> = {
  infra_failure: "FakeYou hit a problem on its side.",
  browser_failure: "The twin's browser failed.",
  audio_failure: "The twin's audio failed.",
  conversation_failure: "The twin could not keep the conversation going.",
  stopped_by_owner: "You stopped the twin.",
  left_by_owner: "You took the twin out.",
  denied_by_host: "The host did not let the twin in.",
  removed_by_host: "The host removed the twin.",
  ended_by_host: "The host ended the meeting.",
  blocked_by_platform: "Google Meet blocked the twin.",
  lobby_timeout_reached: "Nobody let the twin in before it gave up waiting.",
  duration_limit_reached: "The twin reached its time limit.",
  alone_limit_reached: "Everyone else had left.",
  left_by_participant: "Someone in the meeting asked the twin to leave.",
};

const FINISHED = new Set<Phase>(["ended", "failed"]);
const IN_CALL = new Set<Phase>(["admitted", "active"]);

export function phaseLabel(phase: Phase): string {
  return PHASES[phase];
}

export function endingLabel(reason: SessionView["terminal_reason"]): string | undefined {
  return reason ? ENDINGS[reason] : undefined;
}

export function isFinished(session: SessionView): boolean {
  return FINISHED.has(session.phase);
}

export function isNotStarted(session: SessionView): boolean {
  return session.phase === "created" && session.desired_state === "created";
}

export function isLive(session: SessionView): boolean {
  return !isFinished(session) && !isNotStarted(session);
}

export function isStopping(session: SessionView): boolean {
  return isLive(session) && session.desired_state === "stopped";
}

export function isInCall(session: SessionView): boolean {
  return IN_CALL.has(session.phase);
}

export function meetingTitle(session: SessionView): string {
  return session.title ?? session.meeting_id;
}

const WHEN = new Intl.DateTimeFormat(undefined, {
  weekday: "short",
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
});

export function startedLabel(session: SessionView): string {
  return WHEN.format(new Date(session.created_at));
}

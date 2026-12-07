import type { UsageItemView } from "@/api/types.gen";

export type UsageKind = UsageItemView["kind"];

export const USAGE: Record<UsageKind, string> = {
  meeting: "Meetings",
  debrief: "Debriefs",
  answer: "Decision answers",
  lineage: "Lineage runs",
  ingestion: "Memory ingestions",
  reembed: "Re-embeddings",
};

const REASONS: Record<string, string> = {
  denied_by_host: "Host did not let it in",
  lobby_timeout_reached: "Nobody let it in in time",
  browser_failure: "Browser failure",
  audio_failure: "Audio failure",
  conversation_failure: "Conversation failure",
  infra_failure: "FakeYou-side problem",
  blocked_by_platform: "Blocked by Google Meet",
  removed_by_host: "Removed by the host",
  ended_by_host: "Host ended the meeting",
  unknown: "Unknown reason",
};

export function reasonLabel(reason: string): string {
  return REASONS[reason] ?? reason.replaceAll("_", " ");
}

export function formatSeconds(seconds: number): string {
  const total = Math.round(Math.abs(seconds));
  const minutes = Math.floor(total / 60);
  const rest = total % 60;
  const magnitude = total < 60 ? `${total}s` : rest === 0 ? `${minutes}m` : `${minutes}m ${rest}s`;
  return seconds < 0 ? `${magnitude} early` : magnitude;
}

export function formatRate(rate: number | null): string {
  return rate === null ? "No decided joins yet" : `${Math.round(rate * 100)}% let in`;
}

const DAY = new Intl.DateTimeFormat(undefined, { dateStyle: "medium" });
const MOMENT = new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" });

export function dayLabel(iso: string): string {
  const dateOnly = /^\d{4}-\d{2}-\d{2}$/.test(iso);
  return DAY.format(new Date(dateOnly ? `${iso}T12:00:00` : iso));
}

export function momentLabel(iso: string): string {
  return MOMENT.format(new Date(iso));
}

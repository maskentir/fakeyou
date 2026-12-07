import type { DecisionRecordView } from "@/api/types.gen";

export type ItemStatus = DecisionRecordView["status"];
export type SourceKind = "participant" | "twin" | "screen" | "chat";

export const STATUSES: Record<ItemStatus, string> = {
  stated: "Stated",
  proposed: "Proposed",
  needs_owner: "Needs you",
  uncertain: "Unclear",
};

const SPEAKERS: Record<SourceKind, string | undefined> = {
  participant: undefined,
  twin: "Your twin",
  screen: "Shared screen",
  chat: "Meeting chat",
};

const SAID_AT = new Intl.DateTimeFormat(undefined, {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
});

export function saidAt(iso: string): string {
  return SAID_AT.format(new Date(iso));
}

export function speaker(kind: SourceKind, participantId: string): string {
  return SPEAKERS[kind] ?? participantId;
}

export function StatusPill({ status }: { status: ItemStatus }) {
  return (
    <span
      className={`rounded-sm border-2 border-ink px-1.5 font-mono text-xs font-bold uppercase ${status === "needs_owner" ? "bg-red" : "bg-paper"}`}
    >
      {STATUSES[status]}
    </span>
  );
}

export function EvidenceQuote({ quote, said }: { quote: string; said?: string }) {
  return (
    <figure className="relative ml-3 rounded-md border-2 border-ink bg-paper px-3 py-2 text-sm shadow-comic-sm before:absolute before:top-3 before:-left-2 before:size-3 before:rotate-45 before:border-b-2 before:border-l-2 before:border-ink before:bg-paper">
      <blockquote>“{quote}”</blockquote>
      {said ? (
        <figcaption className="mt-1 font-mono text-xs text-muted-foreground">{said}</figcaption>
      ) : null}
    </figure>
  );
}

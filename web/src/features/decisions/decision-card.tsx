import { Link } from "@tanstack/react-router";
import type { DecisionEvidenceView, DecisionRecordView } from "@/api/types.gen";
import { KINDS, STATUSES, saidAt } from "./decision-labels";

const SPEAKERS: Record<DecisionEvidenceView["source_kind"], string | undefined> = {
  participant: undefined,
  twin: "Your twin",
  screen: "Shared screen",
  chat: "Meeting chat",
};

export function speaker(evidence: DecisionEvidenceView): string {
  return SPEAKERS[evidence.source_kind] ?? evidence.participant_id;
}

export function DecisionCard({
  record,
  meetingTitle,
  linked = true,
}: {
  record: DecisionRecordView;
  meetingTitle: string;
  linked?: boolean;
}) {
  const owner = [record.assignee_claim, record.due_text].filter(Boolean).join(" · ");
  return (
    <article className="comic-panel space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="label-tag">{KINDS[record.kind]}</span>
        <span
          className={`rounded-sm border-2 border-ink px-1.5 font-mono text-xs font-bold uppercase ${record.status === "needs_owner" ? "bg-red" : "bg-paper"}`}
        >
          {STATUSES[record.status]}
        </span>
        <Link
          to="/meetings/$meetingId"
          params={{ meetingId: record.meeting_id }}
          className="ml-auto font-mono text-xs font-bold underline underline-offset-4"
        >
          {meetingTitle} · {saidAt(record.meeting_created_at)}
        </Link>
      </div>
      <h3 className="font-sans text-lg font-bold tracking-normal normal-case">
        {linked ? (
          <Link
            to="/decisions/$recordId"
            params={{ recordId: record.record_id }}
            className="underline-offset-4 hover:underline"
          >
            {record.text}
          </Link>
        ) : (
          record.text
        )}
      </h3>
      {owner ? <p className="font-mono text-xs">{owner}</p> : null}
      <ul className="space-y-2">
        {record.evidence.map((evidence) => (
          <li key={`${evidence.entry_id}:${evidence.quote}`}>
            <figure className="relative ml-3 rounded-md border-2 border-ink bg-paper px-3 py-2 text-sm shadow-comic-sm before:absolute before:top-3 before:-left-2 before:size-3 before:rotate-45 before:border-b-2 before:border-l-2 before:border-ink before:bg-paper">
              <blockquote>“{evidence.quote}”</blockquote>
              <figcaption className="mt-1 font-mono text-xs text-muted-foreground">
                {speaker(evidence)} · {saidAt(evidence.at)}
              </figcaption>
            </figure>
          </li>
        ))}
      </ul>
    </article>
  );
}

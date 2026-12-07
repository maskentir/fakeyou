import { Link } from "@tanstack/react-router";
import type { DecisionRecordView } from "@/api/types.gen";
import { EvidenceQuote, StatusPill, saidAt, speaker } from "@/components/evidence";
import { KINDS } from "./decision-labels";

export function DecisionCard({
  record,
  meetingTitle,
  linked = true,
  showText = true,
}: {
  record: DecisionRecordView;
  meetingTitle: string;
  linked?: boolean;
  showText?: boolean;
}) {
  const owner = [record.assignee_claim, record.due_text].filter(Boolean).join(" · ");
  return (
    <article className="comic-panel space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-2">
        <span className="label-tag">{KINDS[record.kind]}</span>
        <StatusPill status={record.status} />
        <Link
          to="/meetings/$meetingId"
          params={{ meetingId: record.meeting_id }}
          className="ml-auto font-mono text-xs font-bold underline underline-offset-4"
        >
          {meetingTitle} · {saidAt(record.meeting_created_at)}
        </Link>
      </div>
      {showText ? (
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
      ) : null}
      {owner ? <p className="font-mono text-xs">{owner}</p> : null}
      <ul className="space-y-2">
        {record.evidence.map((evidence) => (
          <li key={`${evidence.entry_id}:${evidence.quote}`}>
            <EvidenceQuote
              quote={evidence.quote}
              said={`${speaker(evidence.source_kind, evidence.participant_id)} · ${saidAt(evidence.at)}`}
            />
          </li>
        ))}
      </ul>
    </article>
  );
}

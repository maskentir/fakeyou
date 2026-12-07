import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { readDecisionDigestOptions } from "@/api/@tanstack/react-query.gen";
import type { DigestRelationView } from "@/api/types.gen";
import { RELATIONSHIPS } from "./decision-labels";

export function DigestStrip() {
  const digest = useQuery(readDecisionDigestOptions());
  if (!digest.data) {
    return null;
  }
  const { needs_owner, conflicts, changes, pending_review, records } = digest.data;
  const tallies = [
    { label: "New this week", count: records.length, tone: "bg-paper" },
    {
      label: "Need you",
      count: needs_owner.length,
      tone: needs_owner.length ? "bg-red" : "bg-paper",
    },
    {
      label: "May contradict",
      count: conflicts.length,
      tone: conflicts.length ? "bg-red" : "bg-paper",
    },
    { label: "Changed course", count: changes.length, tone: "bg-paper" },
    { label: "To review", count: pending_review.length, tone: "bg-paper" },
  ];
  const flagged = [...conflicts, ...changes].slice(0, 3);
  return (
    <section className="space-y-4" aria-labelledby="this-week">
      <h2 id="this-week" className="text-lg">
        This week
      </h2>
      <ul className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        {tallies.map((tally) => (
          <li key={tally.label} className={`comic-panel p-3 ${tally.tone}`}>
            <p className="font-display text-3xl">{tally.count}</p>
            <p className="font-mono text-xs font-bold uppercase">{tally.label}</p>
          </li>
        ))}
      </ul>
      {flagged.length > 0 ? (
        <ul className="space-y-3">
          {flagged.map((relation) => (
            <Relation
              key={`${relation.earlier.record_id}:${relation.later.record_id}`}
              relation={relation}
            />
          ))}
        </ul>
      ) : null}
    </section>
  );
}

function Relation({ relation }: { relation: DigestRelationView }) {
  return (
    <li className="comic-panel flex flex-wrap items-center gap-3 p-3">
      <Link
        to="/decisions/$recordId"
        params={{ recordId: relation.earlier.record_id }}
        className="min-w-40 flex-1 font-bold underline-offset-4 hover:underline"
      >
        {relation.earlier.text}
      </Link>
      <span className="rounded-sm border-2 border-ink bg-red px-2 font-mono text-xs font-bold uppercase">
        {RELATIONSHIPS[relation.relationship]}
      </span>
      <Link
        to="/decisions/$recordId"
        params={{ recordId: relation.later.record_id }}
        className="min-w-40 flex-1 font-bold underline-offset-4 hover:underline"
      >
        {relation.later.text}
      </Link>
    </li>
  );
}

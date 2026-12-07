import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { readDecisionDigestOptions } from "@/api/@tanstack/react-query.gen";
import type { DecisionDigestView, DigestRelationView } from "@/api/types.gen";
import { asApiError } from "@/lib/api-error";
import { RELATIONSHIPS } from "./decision-labels";

const SHOWN = 5;

function pairKey(relation: DigestRelationView): string {
  return `${relation.earlier.record_id}:${relation.later.record_id}`;
}

export function flaggedRelations(digest: DecisionDigestView): DigestRelationView[] {
  const unique = new Map<string, DigestRelationView>();
  for (const relation of [...digest.conflicts, ...digest.changes, ...digest.pending_review]) {
    unique.set(pairKey(relation), unique.get(pairKey(relation)) ?? relation);
  }
  return [...unique.values()];
}

export function DigestStrip() {
  const digest = useQuery(readDecisionDigestOptions());
  if (digest.isError) {
    return (
      <p role="alert" className="font-bold text-red-text">
        The last 7 days could not be summed up: {asApiError(digest.error).message}
      </p>
    );
  }
  if (!digest.data) {
    return null;
  }
  const { needs_owner, conflicts, changes, records } = digest.data;
  const flagged = flaggedRelations(digest.data);
  const toReview = digest.data.pending_review.filter(
    (relation) => !conflicts.some((conflict) => pairKey(conflict) === pairKey(relation)),
  );
  const tallies = [
    { label: "New", count: records.length, alarm: false },
    { label: "Need you", count: needs_owner.length, alarm: needs_owner.length > 0 },
    { label: "May contradict", count: conflicts.length, alarm: conflicts.length > 0 },
    { label: "Changed course", count: changes.length, alarm: false },
    { label: "Other links to review", count: toReview.length, alarm: false },
  ];
  return (
    <section className="space-y-4" aria-labelledby="last-week">
      <h2 id="last-week" className="text-lg">
        Last 7 days
      </h2>
      <ul className="grid grid-cols-2 gap-3 sm:grid-cols-5">
        {tallies.map((tally) => (
          <li
            key={tally.label}
            className={`comic-panel p-3 ${tally.alarm ? "bg-red" : "bg-paper"}`}
          >
            <p className="font-display text-3xl">{tally.count}</p>
            <p className="font-mono text-xs font-bold uppercase">{tally.label}</p>
          </li>
        ))}
      </ul>
      {flagged.length > 0 ? (
        <ul className="space-y-3">
          {flagged.slice(0, SHOWN).map((relation) => (
            <Relation key={pairKey(relation)} relation={relation} />
          ))}
        </ul>
      ) : null}
      {flagged.length > SHOWN ? (
        <p className="font-mono text-xs font-bold">
          and {flagged.length - SHOWN} more linked pairs
        </p>
      ) : null}
    </section>
  );
}

function Relation({ relation }: { relation: DigestRelationView }) {
  const alarming = relation.relationship === "potential_contradiction";
  return (
    <li className="comic-panel flex flex-wrap items-center gap-3 p-3">
      <Link
        to="/decisions/$recordId"
        params={{ recordId: relation.earlier.record_id }}
        className="min-w-40 flex-1 font-bold underline-offset-4 hover:underline"
      >
        {relation.earlier.text}
      </Link>
      <span
        className={`rounded-sm border-2 border-ink px-2 font-mono text-xs font-bold uppercase ${alarming ? "bg-red" : "bg-lime"}`}
      >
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

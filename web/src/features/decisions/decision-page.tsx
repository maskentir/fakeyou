import { useInfiniteQuery, useMutation, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { useRef } from "react";
import {
  readDecisionLineageInfiniteOptions,
  reviewLineageSuggestionMutation,
} from "@/api/@tanstack/react-query.gen";
import type {
  DecisionRecordView,
  LineageComparisonView,
  LineageSuggestionView,
} from "@/api/types.gen";
import { ErrorPanel, LoadingPanel, Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { asApiError } from "@/lib/api-error";
import { DecisionCard } from "./decision-card";
import { RELATIONSHIPS } from "./decision-labels";
import { useMeetingTitles } from "./meeting-titles";
import { isStaleReview } from "./register-errors";

const LINEAGE_PAGE = 200;

type Relationship = LineageComparisonView["relationship"];
type Pair = { earlier_record_id: string; later_record_id: string };

function pairKey(pair: Pair): string {
  return `${pair.earlier_record_id}:${pair.later_record_id}`;
}

export function suggestionMeeting(
  record: DecisionRecordView,
  suggestion: LineageSuggestionView,
): string {
  return suggestion.later_record_id === record.record_id
    ? record.meeting_id
    : suggestion.other.meeting_id;
}

export function DecisionPage({ recordId }: { recordId: string }) {
  const meetingTitle = useMeetingTitles();
  const linkedHeading = useRef<HTMLHeadingElement>(null);
  const options = readDecisionLineageInfiniteOptions({
    path: { record_id: recordId },
    query: { limit: LINEAGE_PAGE },
  });
  const lineage = useInfiniteQuery({
    ...options,
    initialPageParam: { path: { record_id: recordId }, query: {} },
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const queryClient = useQueryClient();
  const review = useMutation({
    ...reviewLineageSuggestionMutation(),
    onSuccess: () => linkedHeading.current?.focus(),
    onSettled: () => queryClient.invalidateQueries({ queryKey: options.queryKey }),
  });
  if (lineage.isPending) {
    return <LoadingPanel label="Tracing the decision" />;
  }
  if (lineage.isError && !lineage.data) {
    return <ErrorPanel error={lineage.error} />;
  }
  const [first] = lineage.data.pages;
  if (first === undefined) {
    return <ErrorPanel error={new Error("The decision could not be read.")} />;
  }
  const { record, suggestions } = first;
  const comparisons = lineage.data.pages.flatMap((page) => page.comparisons);
  const curated = new Set(comparisons.map(pairKey));
  const linked = comparisons.filter(
    (comparison) => comparison.relationship !== "no_established_relationship",
  );
  const unrelated = comparisons.length - linked.length;
  const accepted = suggestions.filter(
    (suggestion) => suggestion.review_status === "accepted" && !curated.has(pairKey(suggestion)),
  );
  const pending = suggestions.filter((suggestion) => suggestion.review_status === "pending");
  const reviewError = review.error;
  return (
    <div className="space-y-8">
      <header className="space-y-2">
        <Link to="/decisions" className="font-mono text-sm font-bold underline underline-offset-4">
          All decisions
        </Link>
        <h1 className="text-3xl break-words">{record.text}</h1>
      </header>
      <DecisionCard
        record={record}
        meetingTitle={meetingTitle(record.meeting_id)}
        linked={false}
        showText={false}
      />
      {pending.length > 0 ? (
        <Panel tag="Needs you" title="Suggested links">
          <p className="mb-4 max-w-prose">
            FakeYou thinks these decisions are linked. Nothing changes until you accept one.
          </p>
          {reviewError ? (
            <p role="alert" className="mb-4 font-bold text-red-text">
              {isStaleReview(reviewError)
                ? "These links changed elsewhere. The latest ones are below; try again."
                : asApiError(reviewError).message}
            </p>
          ) : null}
          <ul className="space-y-4">
            {pending.map((suggestion) => (
              <li key={`${suggestion.suggestion_id}:${suggestion.revision}`} className="space-y-2">
                <LinkLabel
                  relationship={suggestion.relationship}
                  earlier={suggestion.earlier_record_id === suggestion.other.record_id}
                  note="Suggested by FakeYou"
                />
                <DecisionCard
                  record={suggestion.other}
                  meetingTitle={meetingTitle(suggestion.other.meeting_id)}
                />
                <div className="flex flex-wrap gap-3">
                  {(["accepted", "rejected"] as const).map((verdict) => (
                    <Button
                      key={verdict}
                      size="sm"
                      variant={verdict === "accepted" ? "default" : "outline"}
                      disabled={review.isPending || lineage.isFetching}
                      onClick={() =>
                        review.mutate({
                          path: {
                            meeting_id: suggestionMeeting(record, suggestion),
                            suggestion_id: suggestion.suggestion_id,
                          },
                          body: { review: verdict, replaces: suggestion.revision },
                        })
                      }
                    >
                      {verdict === "accepted" ? "Accept link" : "Not linked"}
                    </Button>
                  ))}
                </div>
              </li>
            ))}
          </ul>
        </Panel>
      ) : null}
      <section className="comic-panel p-5" aria-labelledby="linked-decisions">
        <p className="label-tag mb-2">Lineage</p>
        <h2 id="linked-decisions" ref={linkedHeading} tabIndex={-1} className="mb-4 text-xl">
          Linked decisions
        </h2>
        {linked.length === 0 && accepted.length === 0 ? (
          <p>No other decision is linked to this one yet.</p>
        ) : (
          <ul className="space-y-4">
            {linked.map((comparison) => (
              <li key={comparison.relation_id} className="space-y-2">
                <LinkLabel
                  relationship={comparison.relationship}
                  earlier={comparison.earlier_record_id === comparison.other.record_id}
                  note="Curated"
                />
                <DecisionCard
                  record={comparison.other}
                  meetingTitle={meetingTitle(comparison.other.meeting_id)}
                />
              </li>
            ))}
            {accepted.map((suggestion) => (
              <li key={suggestion.suggestion_id} className="space-y-2">
                <LinkLabel
                  relationship={suggestion.relationship}
                  earlier={suggestion.earlier_record_id === suggestion.other.record_id}
                  note="You accepted this link"
                />
                <DecisionCard
                  record={suggestion.other}
                  meetingTitle={meetingTitle(suggestion.other.meeting_id)}
                />
              </li>
            ))}
          </ul>
        )}
        {unrelated > 0 ? (
          <p className="mt-4 font-mono text-xs font-bold">
            {unrelated} other {unrelated === 1 ? "decision was" : "decisions were"} checked and
            found unrelated.
          </p>
        ) : null}
        {lineage.hasNextPage ? (
          <Button
            className="mt-4"
            variant="outline"
            disabled={lineage.isFetchingNextPage}
            onClick={() => lineage.fetchNextPage()}
          >
            Show more
          </Button>
        ) : null}
      </section>
    </div>
  );
}

function LinkLabel({
  relationship,
  earlier,
  note,
}: {
  relationship: Relationship;
  earlier: boolean;
  note: string;
}) {
  return (
    <p className="flex flex-wrap items-center gap-2 font-mono text-xs font-bold uppercase">
      <span
        className={`rounded-sm border-2 border-ink px-1.5 ${relationship === "potential_contradiction" ? "bg-red" : "bg-lime"}`}
      >
        {RELATIONSHIPS[relationship]}
      </span>
      <span>{earlier ? "Earlier decision" : "Later decision"}</span>
      <span className="text-muted-foreground normal-case">{note}</span>
    </p>
  );
}

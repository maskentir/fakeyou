import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  readDecisionLineageOptions,
  readDecisionLineageQueryKey,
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

export function DecisionPage({ recordId }: { recordId: string }) {
  const meetingTitle = useMeetingTitles();
  const lineage = useQuery(readDecisionLineageOptions({ path: { record_id: recordId } }));
  if (lineage.isPending) {
    return <LoadingPanel label="Tracing the decision" />;
  }
  if (lineage.isError) {
    return <ErrorPanel error={lineage.error} />;
  }
  const { record, comparisons, suggestions } = lineage.data;
  const pending = suggestions.filter((suggestion) => suggestion.review_status === "pending");
  return (
    <div className="space-y-8">
      <header className="space-y-2">
        <Link to="/decisions" className="font-mono text-sm font-bold underline underline-offset-4">
          All decisions
        </Link>
        <h1 className="text-3xl break-words">{record.text}</h1>
      </header>
      <DecisionCard record={record} meetingTitle={meetingTitle(record.meeting_id)} linked={false} />
      {pending.length > 0 ? (
        <Panel tag="Needs you" title="Suggested links">
          <p className="mb-4 max-w-prose">
            FakeYou thinks these decisions are linked. Nothing changes until you accept one.
          </p>
          <ul className="space-y-4">
            {pending.map((suggestion) => (
              <Suggestion
                key={suggestion.suggestion_id}
                record={record}
                suggestion={suggestion}
                meetingTitle={meetingTitle}
              />
            ))}
          </ul>
        </Panel>
      ) : null}
      <Panel tag="Lineage" title="Linked decisions">
        {comparisons.length === 0 &&
        suggestions.every((suggestion) => suggestion.review_status !== "accepted") ? (
          <p>No other decision is linked to this one yet.</p>
        ) : (
          <ul className="space-y-4">
            {comparisons.map((comparison) => (
              <Linked
                key={comparison.relation_id}
                comparison={comparison}
                meetingTitle={meetingTitle}
              />
            ))}
            {suggestions
              .filter((suggestion) => suggestion.review_status === "accepted")
              .map((suggestion) => (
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
      </Panel>
    </div>
  );
}

function LinkLabel({
  relationship,
  earlier,
  note,
}: {
  relationship: LineageComparisonView["relationship"];
  earlier: boolean;
  note: string;
}) {
  return (
    <p className="flex flex-wrap items-center gap-2 font-mono text-xs font-bold uppercase">
      <span className="rounded-sm border-2 border-ink bg-lime px-1.5">
        {RELATIONSHIPS[relationship]}
      </span>
      <span>{earlier ? "Earlier decision" : "Later decision"}</span>
      <span className="text-muted-foreground normal-case">{note}</span>
    </p>
  );
}

function Linked({
  comparison,
  meetingTitle,
}: {
  comparison: LineageComparisonView;
  meetingTitle: (meetingId: string) => string;
}) {
  return (
    <li className="space-y-2">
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
  );
}

export function suggestionMeeting(
  record: DecisionRecordView,
  suggestion: LineageSuggestionView,
): string {
  return suggestion.later_record_id === record.record_id
    ? record.meeting_id
    : suggestion.other.meeting_id;
}

function Suggestion({
  record,
  suggestion,
  meetingTitle,
}: {
  record: DecisionRecordView;
  suggestion: LineageSuggestionView;
  meetingTitle: (meetingId: string) => string;
}) {
  const queryClient = useQueryClient();
  const review = useMutation({
    ...reviewLineageSuggestionMutation(),
    onSuccess: () =>
      queryClient.invalidateQueries({
        queryKey: readDecisionLineageQueryKey({ path: { record_id: record.record_id } }),
      }),
  });
  const decide = (verdict: "accepted" | "rejected") =>
    review.mutate({
      path: {
        meeting_id: suggestionMeeting(record, suggestion),
        suggestion_id: suggestion.suggestion_id,
      },
      body: { review: verdict, replaces: suggestion.revision },
    });
  return (
    <li className="space-y-2">
      <LinkLabel
        relationship={suggestion.relationship}
        earlier={suggestion.earlier_record_id === suggestion.other.record_id}
        note="Suggested by FakeYou"
      />
      <DecisionCard
        record={suggestion.other}
        meetingTitle={meetingTitle(suggestion.other.meeting_id)}
      />
      <div className="flex flex-wrap items-center gap-3">
        <Button size="sm" disabled={review.isPending} onClick={() => decide("accepted")}>
          Accept link
        </Button>
        <Button
          size="sm"
          variant="outline"
          disabled={review.isPending}
          onClick={() => decide("rejected")}
        >
          Not linked
        </Button>
        {review.error ? (
          <p role="alert" className="font-bold text-red-text">
            {asApiError(review.error).message}
          </p>
        ) : null}
      </div>
    </li>
  );
}

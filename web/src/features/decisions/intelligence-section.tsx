import { useMutation, useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { type ReactNode, useMemo, useRef, useState } from "react";
import { listTwinsOptions, readDecisionIntelligenceOptions } from "@/api/@tanstack/react-query.gen";
import { readDecisionIntelligence } from "@/api/sdk.gen";
import type {
  AgedRecordView,
  DecisionIntelligenceView,
  IntelligenceRelationView,
  RecordSectionView,
  RelationSectionView,
  TwinView,
} from "@/api/types.gen";
import { ErrorPanel, LoadingPanel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import { asApiError } from "@/lib/api-error";
import { DecisionCard } from "./decision-card";
import { RELATIONSHIPS } from "./decision-labels";

const WINDOWS = [7, 30, 90] as const;
const ALL_TWINS = "all";
const LIMIT = 20;

type SectionKey =
  | "needs_owner"
  | "current_claims"
  | "unclear"
  | "changes"
  | "conflicts"
  | "pending_review";

const CURSOR_PARAMS: Record<SectionKey, string> = {
  needs_owner: "needs_owner_cursor",
  current_claims: "current_claims_cursor",
  unclear: "unclear_cursor",
  changes: "changes_cursor",
  conflicts: "conflicts_cursor",
  pending_review: "pending_review_cursor",
};

const BUCKET_LABELS: Record<AgedRecordView["age_bucket"], string> = {
  over_90: "Over 90 days",
  "31_90": "31–90 days",
  "8_30": "8–30 days",
  "0_7": "0–7 days",
  unknown: "Unknown date",
};

function ageLabel(item: AgedRecordView): string {
  if (item.age_bucket === "unknown" || item.age_days === null) {
    return "Age unknown — meeting date missing";
  }
  return `${item.age_days} days since the meeting was created`;
}

function sourceLabel(source: IntelligenceRelationView["source"]): string {
  if (source === "machine_suggested") {
    return "Suggestion";
  }
  return source === "owner_accepted" ? "Accepted" : "Curated";
}

export function IntelligenceSection({
  meetingTitle,
}: {
  meetingTitle: (meetingId: string) => string;
}) {
  const [windowDays, setWindowDays] = useState<number>(7);
  const [twinId, setTwinId] = useState<string | undefined>(undefined);
  const [extra, setExtra] = useState<Partial<Record<SectionKey, SectionItem[]>>>({});
  const [cursors, setCursors] = useState<Partial<Record<SectionKey, string | null>>>({});
  const [moreError, setMoreError] = useState<string | null>(null);
  const epoch = useRef(0);

  const since = useMemo(
    () => new Date(Date.now() - windowDays * 86_400_000).toISOString(),
    [windowDays],
  );
  const twins = useQuery(listTwinsOptions());
  const intelligence = useQuery(
    readDecisionIntelligenceOptions({ query: { since, twin_id: twinId, limit: LIMIT } }),
  );

  const resetPages = () => {
    epoch.current += 1;
    setExtra({});
    setCursors({});
    setMoreError(null);
  };

  const baseQuery = { since, twin_id: twinId, limit: LIMIT };
  const more = useMutation({
    mutationFn: async (section: SectionKey) => {
      const seen = epoch.current;
      const cursor = cursors[section] ?? intelligence.data?.[section].next_cursor;
      const { data, error } = await readDecisionIntelligence({
        query: { ...baseQuery, [CURSOR_PARAMS[section]]: cursor ?? undefined },
      });
      if (error !== undefined || data === undefined) {
        const message =
          (error as { error?: { message?: string } } | undefined)?.error?.message ??
          "Could not load more";
        throw new Error(message);
      }
      return { section, view: data, seen };
    },
    onSuccess: ({ section, view, seen }) => {
      if (seen !== epoch.current) {
        return;
      }
      const page = view[section];
      const items: SectionItem[] = "items" in page ? [...page.items] : [];
      setExtra((current) => ({
        ...current,
        [section]: [...(current[section] ?? []), ...items],
      }));
      setCursors((current) => ({ ...current, [section]: page.next_cursor }));
      setMoreError(null);
    },
    onError: (failure) => setMoreError(asApiError(failure).message),
  });

  if (intelligence.isPending || twins.isPending) {
    return <LoadingPanel label="Reading intelligence" />;
  }
  if (intelligence.isError) {
    return <ErrorPanel error={intelligence.error} />;
  }
  if (!intelligence.data) {
    return null;
  }
  const view = intelligence.data;
  const showMore = (section: SectionKey, total: number, shown: number, next: string | null) => {
    if (next === null) {
      return total > shown ? (
        <p className="font-mono text-xs font-bold">
          Showing all {shown} of {total}.
        </p>
      ) : null;
    }
    return (
      <div className="flex flex-wrap items-center gap-3">
        <Button
          variant="outline"
          size="sm"
          disabled={more.isPending}
          onClick={() => more.mutate(section)}
        >
          {more.isPending ? "Loading…" : `Show ${Math.min(total - shown, LIMIT)} more`}
        </Button>
        <p className="font-mono text-xs font-bold">
          Showing {shown} of {total}.
        </p>
      </div>
    );
  };

  return (
    <section className="space-y-4" aria-labelledby="intelligence">
      <header className="space-y-2">
        <p className="label-tag">Decision memory</p>
        <h2 id="intelligence" className="text-lg">
          Decision intelligence
        </h2>
        <p className="text-sm">
          Links group by the later meeting&rsquo;s date; review states are as stored today.
        </p>
      </header>
      <div className="flex flex-wrap items-end gap-4">
        <fieldset>
          <legend className="font-mono text-xs font-bold uppercase">Changes window</legend>
          <div className="flex gap-2">
            {WINDOWS.map((days) => (
              <Button
                key={days}
                variant={windowDays === days ? "secondary" : "outline"}
                size="sm"
                aria-pressed={windowDays === days}
                onClick={() => {
                  setWindowDays(days);
                  resetPages();
                }}
              >
                {days} days
              </Button>
            ))}
          </div>
        </fieldset>
        {twins.data !== undefined && twins.data.length > 0 ? (
          <div className="space-y-1">
            <Label htmlFor="intelligence-twin" className="font-mono text-xs font-bold uppercase">
              Twin
            </Label>
            <select
              id="intelligence-twin"
              className="w-44 rounded-md border-2 border-ink bg-paper px-3 py-2 text-sm font-bold"
              value={twinId ?? ALL_TWINS}
              onChange={(event) => {
                setTwinId(event.target.value === ALL_TWINS ? undefined : event.target.value);
                resetPages();
              }}
            >
              <option value={ALL_TWINS}>All twins</option>
              {twins.data.map((twin: TwinView) => (
                <option key={twin.twin_id} value={twin.twin_id}>
                  {twin.display_name}
                </option>
              ))}
            </select>
          </div>
        ) : null}
      </div>
      {twins.isError ? (
        <p role="alert" className="font-bold text-red-text">
          Twin list could not be read: {asApiError(twins.error).message}
        </p>
      ) : null}
      <Coverage view={view} meetingTitle={meetingTitle} />
      <RecordSection
        id="needs-you"
        title="Needs you"
        scope="All time"
        section={view.needs_owner}
        extra={(extra.needs_owner ?? []) as AgedRecordView[]}
        meetingTitle={meetingTitle}
        footer={showMore(
          "needs_owner",
          view.needs_owner.total,
          view.needs_owner.items.length + (extra.needs_owner ?? []).length,
          cursors.needs_owner ?? view.needs_owner.next_cursor,
        )}
      />
      <RecordSection
        id="current-claims"
        title="Current claims"
        scope="All time"
        section={view.current_claims}
        extra={(extra.current_claims ?? []) as AgedRecordView[]}
        meetingTitle={meetingTitle}
        footer={showMore(
          "current_claims",
          view.current_claims.total,
          view.current_claims.items.length + (extra.current_claims ?? []).length,
          cursors.current_claims ?? view.current_claims.next_cursor,
        )}
      />
      <RecordSection
        id="unclear"
        title="Unclear"
        scope="All time"
        section={view.unclear}
        extra={(extra.unclear ?? []) as AgedRecordView[]}
        meetingTitle={meetingTitle}
        footer={showMore(
          "unclear",
          view.unclear.total,
          view.unclear.items.length + (extra.unclear ?? []).length,
          cursors.unclear ?? view.unclear.next_cursor,
        )}
      />
      <RelationSection
        id="changes"
        title="Changes"
        scope={`Since ${new Date(view.since).toLocaleDateString()}`}
        section={view.changes}
        extra={(extra.changes ?? []) as IntelligenceRelationView[]}
        footer={showMore(
          "changes",
          view.changes.total_links,
          view.changes.items.length + (extra.changes ?? []).length,
          cursors.changes ?? view.changes.next_cursor,
        )}
      />
      <RelationSection
        id="conflicts"
        title="Conflicts"
        scope={`Since ${new Date(view.since).toLocaleDateString()}`}
        section={view.conflicts}
        extra={(extra.conflicts ?? []) as IntelligenceRelationView[]}
        footer={showMore(
          "conflicts",
          view.conflicts.total_links,
          view.conflicts.items.length + (extra.conflicts ?? []).length,
          cursors.conflicts ?? view.conflicts.next_cursor,
        )}
      />
      <RelationSection
        id="pending-review"
        title="Pending review"
        scope="All time"
        section={view.pending_review}
        extra={(extra.pending_review ?? []) as IntelligenceRelationView[]}
        footer={showMore(
          "pending_review",
          view.pending_review.total_links,
          view.pending_review.items.length + (extra.pending_review ?? []).length,
          cursors.pending_review ?? view.pending_review.next_cursor,
        )}
      />
      {moreError !== null ? (
        <p role="alert" className="font-bold text-red-text">
          {moreError}
        </p>
      ) : null}
    </section>
  );
}

type SectionItem = AgedRecordView | IntelligenceRelationView;

function Coverage({
  view,
  meetingTitle,
}: {
  view: DecisionIntelligenceView;
  meetingTitle: (meetingId: string) => string;
}) {
  const records = view.records;
  const relations = view.relations;
  const unreadable = relations.sidecars.filter(
    (sidecar) => sidecar.curated === "invalid" || sidecar.suggestions === "invalid",
  );
  return (
    <div className="space-y-2">
      {records.complete && unreadable.length === 0 ? null : (
        <div role="alert" className="rounded-md border-2 border-ink bg-shade p-3 text-sm">
          <p className="font-bold">This picture is incomplete.</p>
          {!records.complete ? (
            <p>
              {records.meetings} meetings in scope: {records.available} readable
              {records.missing > 0 ? `, ${records.missing} missing` : ""}
              {records.invalid > 0 ? `, ${records.invalid} invalid` : ""}
              {records.unknown_meeting_time > 0
                ? `, ${records.unknown_meeting_time} without a meeting date`
                : ""}
              {records.future_meeting_time > 0
                ? `, ${records.future_meeting_time} dated in the future`
                : ""}
              .
              {records.source_limitations.length > 0
                ? ` Source limits: ${records.source_limitations.join("; ")}.`
                : ""}
            </p>
          ) : null}
          {unreadable.length > 0 ? (
            <ul className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
              {unreadable.map((sidecar) => (
                <li key={`${sidecar.meeting_id}:${sidecar.twin_id}`}>
                  <Link
                    to="/meetings/$meetingId"
                    params={{ meetingId: sidecar.meeting_id }}
                    className="font-mono text-xs font-bold underline underline-offset-4"
                  >
                    Relation data unreadable for {meetingTitle(sidecar.meeting_id)}
                  </Link>
                </li>
              ))}
            </ul>
          ) : null}
        </div>
      )}
      <p className="text-sm">
        Relation links cover compared pairs only — the last {relations.comparison_window_meetings}{" "}
        meetings and {relations.comparison_window_records} records per meeting, with machine
        suggestions {relations.lineage_enabled ? "on" : "off"} — and absence of a link is not proof
        two records are unrelated.
      </p>
    </div>
  );
}

function RecordSection({
  id,
  title,
  scope,
  section,
  extra,
  meetingTitle,
  footer,
}: {
  id: string;
  title: string;
  scope: string;
  section: RecordSectionView;
  extra: AgedRecordView[];
  meetingTitle: (meetingId: string) => string;
  footer: ReactNode;
}) {
  return (
    <section className="space-y-3" aria-labelledby={id}>
      <div className="flex flex-wrap items-baseline gap-x-3">
        <h3 id={id} className="text-base">
          {title}
        </h3>
        <p className="font-mono text-xs font-bold uppercase">{scope}</p>
        <p className="font-mono text-xs font-bold">{section.total} total</p>
      </div>
      <ul className="flex flex-wrap gap-2">
        {section.subtotals.map((subtotal) => (
          <li
            key={subtotal.bucket}
            className="rounded-sm border-2 border-ink bg-paper px-2 font-mono text-xs font-bold"
          >
            {BUCKET_LABELS[subtotal.bucket]}: {subtotal.total}
          </li>
        ))}
      </ul>
      {section.total === 0 ? (
        <p>Nothing here yet.</p>
      ) : (
        <ul className="space-y-4">
          {[...section.items, ...extra].map((item) => (
            <li key={item.record_id}>
              <p className="mb-1 font-mono text-xs font-bold">{ageLabel(item)}</p>
              {item.may_be_replaced_by_record_ids.length > 0 ? (
                <p className="mb-1 text-sm">
                  May be replaced by:{" "}
                  {item.may_be_replaced_by_record_ids.map((recordId) => (
                    <Link
                      key={recordId}
                      to="/decisions/$recordId"
                      params={{ recordId }}
                      aria-label={`May be replaced by record ${recordId}`}
                      className="mr-2 font-mono text-xs font-bold underline underline-offset-4"
                    >
                      {recordId.slice(0, 8)}
                    </Link>
                  ))}
                </p>
              ) : null}
              {item.may_replace_record_ids.length > 0 ? (
                <p className="mb-1 text-sm">
                  May replace:{" "}
                  {item.may_replace_record_ids.map((recordId) => (
                    <Link
                      key={recordId}
                      to="/decisions/$recordId"
                      params={{ recordId }}
                      aria-label={`May replace record ${recordId}`}
                      className="mr-2 font-mono text-xs font-bold underline underline-offset-4"
                    >
                      {recordId.slice(0, 8)}
                    </Link>
                  ))}
                </p>
              ) : null}
              <DecisionCard record={item} meetingTitle={meetingTitle(item.meeting_id)} />
            </li>
          ))}
        </ul>
      )}
      {footer}
    </section>
  );
}

function RelationSection({
  id,
  title,
  scope,
  section,
  extra,
  footer,
}: {
  id: string;
  title: string;
  scope: string;
  section: RelationSectionView;
  extra: IntelligenceRelationView[];
  footer: ReactNode;
}) {
  return (
    <section className="space-y-3" aria-labelledby={id}>
      <div className="flex flex-wrap items-baseline gap-x-3">
        <h3 id={id} className="text-base">
          {title}
        </h3>
        <p className="font-mono text-xs font-bold uppercase">{scope}</p>
        <p className="font-mono text-xs font-bold">{section.total_links} links</p>
      </div>
      {section.total_links === 0 ? (
        <p>Nothing here yet.</p>
      ) : (
        <ul className="space-y-3">
          {[...section.items, ...extra].map((relation) => (
            <RelationRow key={relationKey(relation)} relation={relation} />
          ))}
        </ul>
      )}
      {footer}
    </section>
  );
}

function relationKey(relation: IntelligenceRelationView): string {
  return (
    relation.suggestion_id ??
    `curated:${relation.earlier.record_id}:${relation.later.record_id}:${relation.relationship}`
  );
}

function RelationRow({ relation }: { relation: IntelligenceRelationView }) {
  return (
    <li className="comic-panel flex flex-wrap items-center gap-3 p-3">
      <Link
        to="/decisions/$recordId"
        params={{ recordId: relation.earlier.record_id }}
        className="min-w-40 flex-1 font-bold underline-offset-4 hover:underline"
      >
        {relation.earlier.text}
      </Link>
      <span className="rounded-sm border-2 border-ink bg-lime px-2 font-mono text-xs font-bold uppercase">
        {RELATIONSHIPS[relation.relationship]}
      </span>
      <span className="rounded-sm border-2 border-ink bg-paper px-2 font-mono text-xs font-bold uppercase">
        {sourceLabel(relation.source)}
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

import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { listDecisionsInfiniteOptions } from "@/api/@tanstack/react-query.gen";
import type { DecisionRegisterView, MeetingCoverageView } from "@/api/types.gen";
import { STATUSES } from "@/components/evidence";
import { ErrorPanel, LoadingPanel, Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { Label } from "@/components/ui/label";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { asApiError } from "@/lib/api-error";
import { AskBox } from "./ask-box";
import { DecisionCard } from "./decision-card";
import { KINDS, type Kind, type Status } from "./decision-labels";
import { IntelligenceSection } from "./intelligence-section";
import { useMeetingTitles } from "./meeting-titles";
import { isStaleCursor } from "./register-errors";

export type DecisionFilters = { kind?: Kind; status?: Status };

const ANY = "any";
const PAGE_SIZE = 20;
const FIRST_PAGE = { query: {} };

export function DecisionsPage({ filters }: { filters: DecisionFilters }) {
  const meetingTitle = useMeetingTitles();
  return (
    <div className="space-y-8">
      <header className="space-y-2">
        <p className="label-tag">Decision memory</p>
        <h1 className="text-4xl">Decisions</h1>
      </header>
      <AskBox meetingTitle={meetingTitle} />
      <IntelligenceSection meetingTitle={meetingTitle} />
      <Register filters={filters} meetingTitle={meetingTitle} />
    </div>
  );
}

function Register({
  filters,
  meetingTitle,
}: {
  filters: DecisionFilters;
  meetingTitle: (meetingId: string) => string;
}) {
  const queryClient = useQueryClient();
  const options = listDecisionsInfiniteOptions({ query: { ...filters, limit: PAGE_SIZE } });
  const decisions = useInfiniteQuery({
    ...options,
    initialPageParam: FIRST_PAGE,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const stale = decisions.error !== null && isStaleCursor(decisions.error);
  return (
    <section className="space-y-4" aria-labelledby="register">
      <div className="flex flex-wrap items-end gap-4">
        <h2 id="register" className="mr-auto text-lg">
          Register
        </h2>
        <Filters filters={filters} />
      </div>
      {decisions.isPending ? <LoadingPanel label="Opening the register" /> : null}
      {decisions.isError && !decisions.data ? <ErrorPanel error={decisions.error} /> : null}
      {decisions.data ? (
        <>
          <Coverage
            meetings={decisions.data.pages[0]?.meetings ?? []}
            meetingTitle={meetingTitle}
          />
          <Records pages={decisions.data.pages} meetingTitle={meetingTitle} />
          {decisions.hasNextPage ? (
            <Button
              variant="outline"
              disabled={decisions.isFetchingNextPage}
              onClick={() => decisions.fetchNextPage()}
            >
              Show more
            </Button>
          ) : null}
          {decisions.error && stale ? (
            <div role="alert" className="flex flex-wrap items-center gap-3">
              <p className="font-bold">The register changed while you were reading it.</p>
              <Button
                variant="outline"
                size="sm"
                onClick={() => queryClient.resetQueries({ queryKey: options.queryKey })}
              >
                Start from the top
              </Button>
            </div>
          ) : null}
          {decisions.error && !stale ? (
            <p role="alert" className="font-bold text-red-text">
              {asApiError(decisions.error).message}
            </p>
          ) : null}
        </>
      ) : null}
    </section>
  );
}

function Records({
  pages,
  meetingTitle,
}: {
  pages: DecisionRegisterView[];
  meetingTitle: (meetingId: string) => string;
}) {
  const records = pages.flatMap((page) => page.records);
  if (records.length === 0) {
    return (
      <Panel title="Nothing recorded yet" className="halftone">
        <p>Decisions, action items and open questions appear here once a meeting is debriefed.</p>
      </Panel>
    );
  }
  return (
    <ul className="space-y-4">
      {records.map((record) => (
        <li key={record.record_id}>
          <DecisionCard record={record} meetingTitle={meetingTitle(record.meeting_id)} />
        </li>
      ))}
    </ul>
  );
}

function Coverage({
  meetings,
  meetingTitle,
}: {
  meetings: MeetingCoverageView[];
  meetingTitle: (meetingId: string) => string;
}) {
  const gaps = meetings.filter((meeting) => meeting.debrief !== "available");
  if (gaps.length === 0) {
    return null;
  }
  return (
    <div className="rounded-md border-2 border-ink bg-shade p-3 text-sm">
      <p className="font-bold">
        {gaps.length === 1 ? "One meeting is" : `${gaps.length} meetings are`} not in the register
        yet:
      </p>
      <ul className="mt-1 flex flex-wrap gap-x-4 gap-y-1">
        {gaps.map((meeting) => (
          <li key={meeting.meeting_id}>
            <Link
              to="/meetings/$meetingId"
              params={{ meetingId: meeting.meeting_id }}
              className="font-mono text-xs font-bold underline underline-offset-4"
            >
              {meetingTitle(meeting.meeting_id)}
            </Link>
          </li>
        ))}
      </ul>
    </div>
  );
}

function Filters({ filters }: { filters: DecisionFilters }) {
  const navigate = useNavigate({ from: "/decisions/" });
  const set = (next: DecisionFilters) =>
    navigate({ search: (current) => ({ ...current, ...next }), replace: true });
  return (
    <div className="flex flex-wrap gap-3">
      <div className="space-y-1">
        <Label htmlFor="kind-filter" className="font-mono text-xs font-bold uppercase">
          Kind
        </Label>
        <Select
          value={filters.kind ?? ANY}
          onValueChange={(value) => set({ kind: value === ANY ? undefined : (value as Kind) })}
        >
          <SelectTrigger id="kind-filter" className="w-44">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ANY}>Everything</SelectItem>
            {Object.entries(KINDS).map(([value, label]) => (
              <SelectItem key={value} value={value}>
                {label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
      <div className="space-y-1">
        <Label htmlFor="status-filter" className="font-mono text-xs font-bold uppercase">
          Status
        </Label>
        <Select
          value={filters.status ?? ANY}
          onValueChange={(value) => set({ status: value === ANY ? undefined : (value as Status) })}
        >
          <SelectTrigger id="status-filter" className="w-40">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            <SelectItem value={ANY}>Any status</SelectItem>
            {Object.entries(STATUSES).map(([value, label]) => (
              <SelectItem key={value} value={value}>
                {label}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
      </div>
    </div>
  );
}

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { ExternalLink } from "lucide-react";
import { useState } from "react";
import {
  listCalendarMeetingsOptions,
  listCalendarMeetingsQueryKey,
  meOptions,
  skipCalendarMeetingMutation,
  unskipCalendarMeetingMutation,
} from "@/api/@tanstack/react-query.gen";
import type { CalendarMeetingView, CalendarView } from "@/api/types.gen";
import { ErrorPanel, LoadingPanel, Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { useJoinProfile } from "@/features/setup/join-profile-form";
import { asApiError } from "@/lib/api-error";
import { RECONNECT_CALENDAR_PATH } from "@/lib/paths";
import { useCalendar } from "./calendar-queries";
import { ChiefOfStaffBrief } from "./chief-of-staff-brief";
import { byDay, dayLabel, meetingStatus, type Tone, timeRange } from "./meeting-status";

const TONES: Record<Tone, string> = {
  go: "bg-lime text-ink",
  done: "bg-ink text-lime",
  idle: "bg-shade text-ink",
  warn: "bg-red text-ink",
};

function TechnicalDetail({
  detail,
  className = "text-muted-foreground",
}: {
  detail: string;
  className?: string;
}) {
  return (
    <details>
      <summary
        className={`cursor-pointer py-1 text-xs font-bold underline underline-offset-4 ${className}`}
      >
        Technical detail
      </summary>
      <p className={`mt-1 font-mono text-xs break-all ${className}`}>{detail}</p>
    </details>
  );
}

function syncFailure(calendar: CalendarView): string {
  const error = calendar.last_error ?? "";
  if (error.includes("revoked") || error.includes("unreadable")) {
    return "The calendar connection no longer works, so auto-join has nothing to read.";
  }
  if (calendar.auto_join) {
    return "The last calendar sync failed. FakeYou keeps retrying while auto-join is on.";
  }
  return "The last calendar sync failed.";
}

export function UpcomingPage() {
  const { calendar, notConnected } = useCalendar();
  if (calendar.isPending) {
    return <LoadingPanel label="Reading your calendar" />;
  }
  if (notConnected) {
    return <ConnectCalendar />;
  }
  if (calendar.isError) {
    return <ErrorPanel error={calendar.error} />;
  }
  return <Agenda calendar={calendar.data} />;
}

function Agenda({ calendar }: { calendar: CalendarView }) {
  const me = useQuery(meOptions());
  const twin = me.data?.twins.find((candidate) => candidate.twin_id === calendar.twin_id);
  const { profile } = useJoinProfile(twin?.twin_id);
  const ready = calendar.auto_join && twin !== undefined && profile.isSuccess;
  return (
    <div className="space-y-8">
      <CalendarStrip calendar={calendar} twinName={twin?.display_name} ready={ready} />
      <MeetingList ready={ready} twinId={calendar.twin_id ?? undefined} />
    </div>
  );
}

function ConnectCalendar() {
  return (
    <div className="space-y-6">
      <h1 className="text-3xl">Upcoming</h1>
      <Panel tag="Step one" title="Connect your calendar">
        <p className="mb-4 max-w-prose">
          FakeYou reads your Google Calendar to know which meetings your twin should join. Grant
          calendar access once and the twin shows up on time.
        </p>
        <Button asChild>
          <a href={RECONNECT_CALENDAR_PATH}>Connect Google Calendar</a>
        </Button>
      </Panel>
    </div>
  );
}

export function CalendarStrip({
  calendar,
  twinName,
  ready,
}: {
  calendar: CalendarView;
  twinName: string | undefined;
  ready: boolean;
}) {
  return (
    <section className="comic-panel flex flex-wrap items-center gap-x-6 gap-y-3 p-4 motion-safe:animate-drop">
      <h1 className="text-3xl">Upcoming</h1>
      <span className={`label-tag ${ready ? "" : "bg-red text-ink"}`}>
        {ready ? `Auto-join on · ${twinName}` : "Auto-join is not ready"}
      </span>
      {calendar.last_synced_at ? (
        <span className="font-mono text-xs">
          Synced {new Date(calendar.last_synced_at).toLocaleTimeString()}
        </span>
      ) : null}
      <Button asChild variant="outline" size="sm" className="ml-auto">
        <Link to="/setup">{ready ? "Change setup" : "Finish setup"}</Link>
      </Button>
      {calendar.last_error ? (
        <div className="w-full rounded-sm bg-red px-3 py-2 font-bold text-ink">
          <p role="alert">
            {syncFailure(calendar)}{" "}
            <a href={RECONNECT_CALENDAR_PATH} className="underline underline-offset-4">
              Reconnect Google Calendar
            </a>
          </p>
          <TechnicalDetail detail={calendar.last_error} className="text-ink" />
        </div>
      ) : null}
    </section>
  );
}

export function MeetingList({ ready, twinId }: { ready: boolean; twinId?: string }) {
  const meetings = useQuery(listCalendarMeetingsOptions());
  const [selectedId, setSelectedId] = useState<string | null>(null);
  if (meetings.isPending) {
    return <LoadingPanel label="Lining up meetings" />;
  }
  if (meetings.isError) {
    return <ErrorPanel error={meetings.error} />;
  }
  if (meetings.data.length === 0) {
    return (
      <Panel title="Nothing on the calendar" className="halftone">
        <p>No meetings with a Google Meet link in the next day. Your twin is resting.</p>
      </Panel>
    );
  }
  const selected = meetings.data.find((meeting) => meeting.event_id === selectedId);
  return (
    <div className="space-y-6">
      {byDay(meetings.data).map(([first, ...rest]) =>
        first ? (
          <section key={first.starts_at} className="space-y-3">
            <h2 className="text-lg">{dayLabel(first.starts_at)}</h2>
            <ul className="space-y-3">
              {[first, ...rest].map((meeting, index) => (
                <MeetingRow
                  key={meeting.event_id}
                  meeting={meeting}
                  ready={ready}
                  index={index}
                  briefOpen={selectedId === meeting.event_id}
                  onToggleBrief={
                    twinId
                      ? () =>
                          setSelectedId((current) =>
                            current === meeting.event_id ? null : meeting.event_id,
                          )
                      : undefined
                  }
                />
              ))}
            </ul>
          </section>
        ) : null,
      )}
      {selected && twinId ? (
        <ChiefOfStaffBrief
          key={selected.event_id}
          twinId={twinId}
          meetingId={selected.meeting_id ?? undefined}
        />
      ) : null}
    </div>
  );
}

export function MeetingRow({
  meeting,
  ready,
  index,
  briefOpen = false,
  onToggleBrief,
}: {
  meeting: CalendarMeetingView;
  ready: boolean;
  index: number;
  briefOpen?: boolean;
  onToggleBrief?: () => void;
}) {
  const queryClient = useQueryClient();
  const refresh = () => queryClient.invalidateQueries({ queryKey: listCalendarMeetingsQueryKey() });
  const skip = useMutation({ ...skipCalendarMeetingMutation(), onSuccess: refresh });
  const unskip = useMutation({ ...unskipCalendarMeetingMutation(), onSuccess: refresh });
  const status = meetingStatus(meeting, ready);
  const path = { path: { event_id: meeting.event_id } };
  const failed = skip.error ?? unskip.error;
  return (
    <li
      className="comic-panel flex flex-wrap items-center gap-x-4 gap-y-2 p-4 motion-safe:animate-slide"
      style={{ animationDelay: `${index * 0.06}s` }}
    >
      <span className="w-32 font-mono text-sm font-bold">
        {timeRange(meeting.starts_at, meeting.ends_at)}
      </span>
      <div className="min-w-48 flex-1">
        {meeting.meeting_id ? (
          <Link
            to="/meetings/$meetingId"
            params={{ meetingId: meeting.meeting_id }}
            className="font-bold underline underline-offset-4"
          >
            {meeting.title}
          </Link>
        ) : (
          <p className="font-bold">{meeting.title}</p>
        )}
        {status.detail ? <p className="text-sm text-muted-foreground">{status.detail}</p> : null}
        {status.code ? <TechnicalDetail detail={`Code: ${status.code}`} /> : null}
        {failed ? (
          <p role="alert" className="text-sm font-bold text-red-text">
            {asApiError(failed).message}
          </p>
        ) : null}
      </div>
      <span
        className={`rounded-sm border-2 border-ink px-2 py-0.5 font-mono text-xs font-bold tracking-wider uppercase ${TONES[status.tone]}`}
      >
        {status.label}
      </span>
      <div className="flex gap-2">
        {status.canSkip ? (
          <Button
            variant="outline"
            size="sm"
            onClick={() => skip.mutate(path)}
            disabled={skip.isPending}
          >
            Skip
          </Button>
        ) : null}
        {status.canUnskip ? (
          <Button size="sm" onClick={() => unskip.mutate(path)} disabled={unskip.isPending}>
            Send twin
          </Button>
        ) : null}
        {onToggleBrief ? (
          <Button variant="outline" size="sm" onClick={onToggleBrief} aria-expanded={briefOpen}>
            {briefOpen ? "Hide brief" : "Brief"}
          </Button>
        ) : null}
        <Button asChild variant="ghost" size="icon-sm" aria-label={`Open ${meeting.title} in Meet`}>
          <a href={meeting.meet_link} target="_blank" rel="noreferrer">
            <ExternalLink />
          </a>
        </Button>
      </div>
    </li>
  );
}

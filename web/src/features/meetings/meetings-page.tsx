import { useQuery } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import { listSessionsOptions } from "@/api/@tanstack/react-query.gen";
import type { SessionView } from "@/api/types.gen";
import { ErrorPanel, LoadingPanel, Panel } from "@/components/panels";
import { LiveBars } from "./live-badge";
import { endingLabel, isLive, meetingTitle, phaseLabel, startedLabel } from "./session-labels";

export function MeetingsPage() {
  const sessions = useQuery(listSessionsOptions());
  if (sessions.isPending) {
    return <LoadingPanel label="Pulling the meeting files" />;
  }
  if (sessions.isError) {
    return <ErrorPanel error={sessions.error} />;
  }
  const newest = [...sessions.data].sort((first, second) =>
    second.created_at.localeCompare(first.created_at),
  );
  const live = newest.filter(isLive);
  const past = newest.filter((session) => !isLive(session));
  return (
    <div className="space-y-8">
      <h1 className="text-4xl">Meetings</h1>
      {live.length > 0 ? (
        <section className="space-y-3" aria-labelledby="live-now">
          <h2 id="live-now" className="text-lg">
            Live now
          </h2>
          <ul className="space-y-3">
            {live.map((session) => (
              <SessionRow key={session.meeting_id} session={session} live />
            ))}
          </ul>
        </section>
      ) : null}
      {past.length > 0 ? (
        <section className="space-y-3" aria-labelledby="past">
          <h2 id="past" className="text-lg">
            Past meetings
          </h2>
          <ul className="space-y-3">
            {past.map((session) => (
              <SessionRow key={session.meeting_id} session={session} live={false} />
            ))}
          </ul>
        </section>
      ) : null}
      {newest.length === 0 ? (
        <Panel title="No meetings yet" className="halftone">
          <p>Once your twin attends a meeting, its debrief and decisions land here.</p>
        </Panel>
      ) : null}
    </div>
  );
}

function SessionRow({ session, live }: { session: SessionView; live: boolean }) {
  const ending = endingLabel(session.terminal_reason);
  return (
    <li>
      <Link
        to="/meetings/$meetingId"
        params={{ meetingId: session.meeting_id }}
        className={`comic-panel flex flex-wrap items-center gap-x-4 gap-y-1 p-4 transition-transform hover:-translate-y-0.5 motion-reduce:transition-none ${live ? "bg-lime" : ""}`}
      >
        <span className="w-40 font-mono text-sm font-bold">{startedLabel(session)}</span>
        <span className="min-w-48 flex-1">
          <span className="block font-bold">{meetingTitle(session)}</span>
          {ending ? <span className="block text-sm text-muted-foreground">{ending}</span> : null}
        </span>
        <span className="inline-flex items-center gap-2 rounded-sm border-2 border-ink bg-paper px-2 py-0.5 font-mono text-xs font-bold tracking-wider uppercase">
          {live ? <LiveBars /> : null}
          {phaseLabel(session.phase)}
        </span>
      </Link>
    </li>
  );
}

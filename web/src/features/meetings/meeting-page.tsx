import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import {
  forgetMeetingMutation,
  joinSessionMutation,
  listSessionsQueryKey,
  readSessionOptions,
  readSessionQueryKey,
  stopSessionMutation,
} from "@/api/@tanstack/react-query.gen";
import type { ForgetView, SessionView } from "@/api/types.gen";
import { ErrorPanel, LoadingPanel, Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { asApiError } from "@/lib/api-error";
import { DebriefSection } from "./debrief-section";
import { LiveBars } from "./live-badge";
import { LIVE_REFRESH_MS, type LiveLine, useSessionEvents } from "./live-events";
import {
  endingLabel,
  isFinished,
  isInCall,
  isLive,
  isNotStarted,
  isStopping,
  meetingTitle,
  phaseLabel,
  startedLabel,
} from "./session-labels";

export function MeetingPage({ meetingId }: { meetingId: string }) {
  const session = useQuery({
    ...readSessionOptions({ path: { meeting_id: meetingId } }),
    refetchInterval: (query) =>
      query.state.data && isLive(query.state.data) ? LIVE_REFRESH_MS : false,
  });
  const live = session.data !== undefined && isLive(session.data);
  const liveTranscript = useSessionEvents(meetingId, live);
  if (session.isPending) {
    return <LoadingPanel label="Opening the meeting file" />;
  }
  if (session.isError) {
    return <ErrorPanel error={session.error} />;
  }
  return (
    <div className="space-y-8">
      <header className="space-y-2">
        <Link to="/meetings" className="font-mono text-sm font-bold underline underline-offset-4">
          All meetings
        </Link>
        <h1 className="text-4xl break-words">{meetingTitle(session.data)}</h1>
        <p className="font-mono text-sm">{startedLabel(session.data)}</p>
      </header>
      <StatusPanel session={session.data} twinSpeaking={liveTranscript.twinSpeaking} />
      {live || liveTranscript.lines.length > 0 ? (
        <LiveTranscriptPanel
          lines={liveTranscript.lines}
          speaking={liveTranscript.twinSpeaking}
          live={live}
        />
      ) : null}
      {isFinished(session.data) ? (
        <DebriefSection meetingId={meetingId} />
      ) : (
        <Panel title="Debrief" tag="After the meeting">
          <p>The debrief is written once the meeting ends.</p>
        </Panel>
      )}
      {isFinished(session.data) ? <ForgetSection meetingId={meetingId} /> : null}
    </div>
  );
}

function StatusPanel({
  session,
  twinSpeaking = false,
}: {
  session: SessionView;
  twinSpeaking?: boolean;
}) {
  const queryClient = useQueryClient();
  const meeting = { path: { meeting_id: session.meeting_id } };
  const settle = (updated: SessionView) => {
    queryClient.setQueryData(readSessionQueryKey(meeting), updated);
    void queryClient.invalidateQueries({ queryKey: listSessionsQueryKey() });
  };
  const stop = useMutation({ ...stopSessionMutation(), onSuccess: settle });
  const join = useMutation({ ...joinSessionMutation(), onSuccess: settle });
  const live = isLive(session);
  const stopping = isStopping(session);
  const ending = endingLabel(session.terminal_reason);
  const failed = stop.error ?? join.error;
  return (
    <section
      className={`comic-panel flex flex-wrap items-center gap-4 p-5 motion-safe:animate-drop ${live ? "bg-lime" : ""}`}
    >
      <div className="flex-1 space-y-1">
        <p className="label-tag">{live ? "Live" : "Status"}</p>
        <p aria-live="polite" className="flex items-center gap-3 font-display text-2xl uppercase">
          {isInCall(session) && !stopping ? <LiveBars /> : null}
          {stopping ? "Stopping" : phaseLabel(session.phase)}
        </p>
        {twinSpeaking ? (
          <p className="font-mono text-xs font-bold uppercase">Twin is speaking</p>
        ) : null}
        {ending ? <p className="font-bold">{ending}</p> : null}
        {failed ? (
          <p role="alert" className="font-bold text-red-text">
            {asApiError(failed).message}
          </p>
        ) : null}
      </div>
      {live && !stopping ? (
        <Button
          variant="destructive"
          size="lg"
          disabled={stop.isPending}
          onClick={() => stop.mutate(meeting)}
        >
          Stop the twin
        </Button>
      ) : null}
      {isNotStarted(session) ? (
        <Button size="lg" disabled={join.isPending} onClick={() => join.mutate(meeting)}>
          Send the twin
        </Button>
      ) : null}
    </section>
  );
}

function LiveTranscriptPanel({
  lines,
  speaking,
  live,
}: {
  lines: LiveLine[];
  speaking: boolean;
  live: boolean;
}) {
  const scroller = useRef<HTMLDivElement | null>(null);
  const stickToBottom = useRef(true);
  const last = lines.at(-1);
  const lastSignal = last === undefined ? "" : `${last.key}:${last.text}`;
  useEffect(() => {
    const element = scroller.current;
    if (element !== null && lastSignal !== "" && stickToBottom.current) {
      element.scrollTop = element.scrollHeight;
    }
  }, [lastSignal]);
  return (
    <Panel title="Live transcript" tag={live ? "As it happens" : "From while you watched"}>
      {speaking ? (
        <p
          aria-live="polite"
          className="mb-3 flex items-center gap-2 font-mono text-xs font-bold uppercase"
        >
          <LiveBars /> Twin is speaking
        </p>
      ) : null}
      {lines.length === 0 ? (
        <p>Lines appear here as people speak. The debrief keeps the full record afterwards.</p>
      ) : (
        <div
          ref={scroller}
          role="log"
          aria-label="Live transcript"
          className="max-h-96 space-y-3 overflow-y-auto pr-1"
          onScroll={(event) => {
            const element = event.currentTarget;
            stickToBottom.current =
              element.scrollHeight - element.scrollTop - element.clientHeight < 180;
          }}
        >
          {lines.map((line) => (
            <article
              key={line.key}
              className={`rounded-md border-2 border-ink px-3 py-2 ${line.twin ? "bg-lime" : "bg-paper"}`}
            >
              <p className="font-mono text-xs font-bold uppercase">{line.speaker}</p>
              <p>{line.text}</p>
            </article>
          ))}
        </div>
      )}
    </Panel>
  );
}

function ForgetSection({ meetingId }: { meetingId: string }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [confirming, setConfirming] = useState(false);
  const [partial, setPartial] = useState<ForgetView | null>(null);
  const forget = useMutation({
    ...forgetMeetingMutation(),
    onSuccess: async (outcome) => {
      if (!outcome.complete) {
        setPartial(outcome);
        setConfirming(false);
        return;
      }
      queryClient.removeQueries({
        queryKey: readSessionQueryKey({ path: { meeting_id: meetingId } }),
      });
      await queryClient.invalidateQueries({ queryKey: listSessionsQueryKey() });
      await navigate({ to: "/meetings", search: { forgotten: true } });
    },
  });
  const erase = () =>
    forget.mutate({ path: { meeting_id: meetingId }, body: { keep_record: false } });
  return (
    <Panel title="Forget this meeting" tag="Privacy">
      <p className="mb-4 max-w-prose">
        Erases the transcript, the twin's memory of it and its debrief. Decisions quoted from it
        lose their evidence.
      </p>
      {partial ? <PartialForget outcome={partial} /> : null}
      {confirming ? (
        <fieldset className="flex flex-wrap items-center gap-3">
          <legend className="sr-only">Confirm forget</legend>
          <p className="w-full font-bold">This cannot be undone.</p>
          <Button variant="destructive" disabled={forget.isPending} onClick={erase}>
            Forget for good
          </Button>
          <Button variant="outline" autoFocus onClick={() => setConfirming(false)}>
            Keep it
          </Button>
        </fieldset>
      ) : (
        <Button variant="outline" onClick={() => setConfirming(true)}>
          {partial ? "Try forgetting again" : "Forget this meeting"}
        </Button>
      )}
      {forget.error ? (
        <p role="alert" className="mt-3 font-bold text-red-text">
          {asApiError(forget.error).message}
        </p>
      ) : null}
    </Panel>
  );
}

function PartialForget({ outcome }: { outcome: ForgetView }) {
  const left = outcome.stages.filter((stage) => stage.status !== "removed");
  return (
    <div role="alert" className="mb-4 rounded-md border-2 border-ink bg-red p-3 text-ink">
      <p className="font-bold">Some of this meeting could not be erased yet.</p>
      <ul className="mt-1 list-disc pl-5 text-sm">
        {left.map((stage) => (
          <li key={stage.stage}>
            {stage.stage}: {stage.detail ?? stage.status}
          </li>
        ))}
      </ul>
    </div>
  );
}

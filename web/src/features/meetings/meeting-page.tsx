import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "@tanstack/react-router";
import { useState } from "react";
import {
  forgetMeetingMutation,
  listSessionsQueryKey,
  readSessionOptions,
  readSessionQueryKey,
  stopSessionMutation,
} from "@/api/@tanstack/react-query.gen";
import type { SessionView } from "@/api/types.gen";
import { ErrorPanel, LoadingPanel, Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { asApiError } from "@/lib/api-error";
import { DebriefSection } from "./debrief-section";
import { LiveBars } from "./live-badge";
import { useSessionEvents } from "./live-events";
import {
  endingLabel,
  isFinished,
  isInCall,
  isLive,
  meetingTitle,
  phaseLabel,
  startedLabel,
} from "./session-labels";

export function MeetingPage({ meetingId }: { meetingId: string }) {
  const session = useQuery(readSessionOptions({ path: { meeting_id: meetingId } }));
  const live = session.data !== undefined && isLive(session.data);
  useSessionEvents(meetingId, live);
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
      <StatusPanel session={session.data} />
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

function StatusPanel({ session }: { session: SessionView }) {
  const queryClient = useQueryClient();
  const stop = useMutation({
    ...stopSessionMutation(),
    onSuccess: (updated) => {
      queryClient.setQueryData(
        readSessionQueryKey({ path: { meeting_id: session.meeting_id } }),
        updated,
      );
      void queryClient.invalidateQueries({ queryKey: listSessionsQueryKey() });
    },
  });
  const live = isLive(session);
  const stopping = session.desired_state === "stopped" && live;
  const ending = endingLabel(session.terminal_reason);
  return (
    <section
      className={`comic-panel flex flex-wrap items-center gap-4 p-5 motion-safe:animate-drop ${live ? "bg-lime" : ""}`}
      aria-live="polite"
    >
      <div className="flex-1 space-y-1">
        <p className="label-tag">{live ? "Live" : "Status"}</p>
        <p className="flex items-center gap-3 font-display text-2xl uppercase">
          {isInCall(session) ? <LiveBars /> : null}
          {stopping ? "Stopping" : phaseLabel(session.phase)}
        </p>
        {ending ? <p className="font-bold">{ending}</p> : null}
        {stop.error ? (
          <p role="alert" className="font-bold text-red-text">
            {asApiError(stop.error).message}
          </p>
        ) : null}
      </div>
      {live && !stopping ? (
        <Button
          variant="destructive"
          size="lg"
          disabled={stop.isPending}
          onClick={() => stop.mutate({ path: { meeting_id: session.meeting_id } })}
        >
          Stop the twin
        </Button>
      ) : null}
    </section>
  );
}

function ForgetSection({ meetingId }: { meetingId: string }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const [confirming, setConfirming] = useState(false);
  const forget = useMutation({
    ...forgetMeetingMutation(),
    onSuccess: async () => {
      queryClient.removeQueries({
        queryKey: readSessionQueryKey({ path: { meeting_id: meetingId } }),
      });
      await queryClient.invalidateQueries({ queryKey: listSessionsQueryKey() });
      await navigate({ to: "/meetings" });
    },
  });
  return (
    <Panel title="Forget this meeting" tag="Privacy">
      <p className="mb-4 max-w-prose">
        Erases the transcript, the twin's memory of it and its debrief. Decisions quoted from it
        lose their evidence.
      </p>
      {confirming ? (
        <fieldset className="flex flex-wrap items-center gap-3">
          <legend className="sr-only">Confirm forget</legend>
          <p className="w-full font-bold">This cannot be undone.</p>
          <Button
            variant="destructive"
            disabled={forget.isPending}
            onClick={() =>
              forget.mutate({ path: { meeting_id: meetingId }, body: { keep_record: false } })
            }
          >
            Forget for good
          </Button>
          <Button variant="outline" onClick={() => setConfirming(false)}>
            Keep it
          </Button>
        </fieldset>
      ) : (
        <Button variant="outline" onClick={() => setConfirming(true)}>
          Forget this meeting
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

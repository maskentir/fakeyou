import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import {
  readDebriefArtifactOptions,
  readDebriefArtifactQueryKey,
  submitDebriefMutation,
} from "@/api/@tanstack/react-query.gen";
import type {
  DebriefItem,
  DebriefReport,
  DebriefView,
  EvidenceRef,
  EvidenceSource,
} from "@/api/types.gen";
import { ErrorPanel, LoadingPanel, Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { asApiError } from "@/lib/api-error";
import { groupItems, statusLabel } from "./debrief-groups";

export const DEBRIEF_POLL_MS = 5000;
export const DEBRIEF_PATIENCE_MS = 10 * 60 * 1000;

const NOTICES: Record<DebriefView["status"], string | undefined> = {
  available: undefined,
  missing: "No debrief yet.",
  stale: "The meeting record changed after this debrief was written.",
  invalid: "The stored debrief could not be read.",
  source_expired: "The meeting record is gone, so no debrief can be written.",
};

function notice(view: DebriefView): string | undefined {
  if (!view.record_available && view.report === null) {
    return "No recording was kept for this meeting, so there is nothing to debrief.";
  }
  if (view.status === "invalid" && view.report !== null) {
    return "This debrief is being repaired; what was written so far is below.";
  }
  return NOTICES[view.status];
}

export function DebriefSection({
  meetingId,
  pollMs = DEBRIEF_POLL_MS,
  patienceMs = DEBRIEF_PATIENCE_MS,
}: {
  meetingId: string;
  pollMs?: number;
  patienceMs?: number;
}) {
  const queryClient = useQueryClient();
  const [asked, setAsked] = useState(false);
  const [expired, setExpired] = useState(false);
  const meeting = { path: { meeting_id: meetingId } };
  const debrief = useQuery({
    ...readDebriefArtifactOptions(meeting),
    refetchInterval: (query) => {
      const view = query.state.data;
      const waiting = view?.writing || (asked && view?.status !== "available");
      return waiting && !expired ? pollMs : false;
    },
  });
  useEffect(() => {
    const waiting = debrief.data?.writing || (asked && debrief.data?.status !== "available");
    if (!waiting) {
      return;
    }
    const timer = setTimeout(() => setExpired(true), patienceMs);
    return () => clearTimeout(timer);
  }, [asked, debrief.data?.writing, debrief.data?.status, patienceMs]);
  const write = useMutation({
    ...submitDebriefMutation(),
    onSuccess: () => {
      setAsked(true);
      setExpired(false);
      void queryClient.invalidateQueries({ queryKey: readDebriefArtifactQueryKey(meeting) });
    },
  });
  if (debrief.isPending) {
    return <LoadingPanel label="Reading the debrief" />;
  }
  if (debrief.isError) {
    return <ErrorPanel error={debrief.error} />;
  }
  const view = debrief.data;
  const writing = view.writing || (asked && view.status !== "available");
  const overdue = writing && expired;
  const canWrite =
    view.record_available && view.status !== "source_expired" && view.status !== "available";
  const message = notice(view);
  return (
    <Panel title="Debrief" tag={view.report ? `${view.report.items.length} items` : "Debrief"}>
      {message ? <p className="mb-4 font-bold">{message}</p> : null}
      {view.report ? <Report report={view.report} /> : null}
      {writing && !overdue ? (
        <p role="status" className="label-tag mt-4">
          Writing, this takes a minute
        </p>
      ) : null}
      {overdue ? (
        <p role="alert" className="mt-4 font-bold text-red-text">
          This is taking longer than usual. Try again in a while.
        </p>
      ) : null}
      {canWrite && (!writing || overdue) ? (
        <Button
          className="mt-4"
          disabled={write.isPending}
          onClick={() => write.mutate({ ...meeting, body: { force: view.report !== null } })}
        >
          {view.report ? "Rewrite the debrief" : "Write the debrief"}
        </Button>
      ) : null}
      {write.error ? (
        <p role="alert" className="mt-3 font-bold text-red-text">
          {asApiError(write.error).message}
        </p>
      ) : null}
    </Panel>
  );
}

export function Report({ report }: { report: DebriefReport }) {
  const groups = groupItems(report.items);
  const sources = new Map(report.evidence_sources.map((source) => [source.id, source]));
  if (groups.length === 0) {
    return <p>The twin found no decisions, actions or open questions in this meeting.</p>;
  }
  return (
    <div className="space-y-6">
      {groups.map((group) => (
        <section key={group.title} className="space-y-3">
          <h3 className="text-base">{group.title}</h3>
          <ul className="space-y-4">
            {group.items.map((item) => (
              <Item key={itemKey(item)} item={item} sources={sources} />
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

function itemKey(item: DebriefItem): string {
  return [item.kind, item.text, ...item.evidence.map((evidence) => evidence.entry_id)].join(":");
}

const SPEAKERS: Record<EvidenceSource["kind"], string | undefined> = {
  participant: undefined,
  twin: "Your twin",
  screen: "Shared screen",
  chat: "Meeting chat",
};

const SAID_AT = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });

export function attribution(
  evidence: EvidenceRef,
  sources: Map<string, EvidenceSource>,
): string | undefined {
  const source = sources.get(evidence.entry_id);
  if (source === undefined) {
    return undefined;
  }
  const who = SPEAKERS[source.kind] ?? source.participant_id;
  return `${who} · ${SAID_AT.format(new Date(source.at))}`;
}

function Item({ item, sources }: { item: DebriefItem; sources: Map<string, EvidenceSource> }) {
  const owner = [item.assignee_claim, item.due_text].filter(Boolean).join(" · ");
  return (
    <li className="rounded-md border-2 border-ink bg-cream p-3">
      <div className="flex flex-wrap items-start gap-2">
        <p className="flex-1 font-bold">{item.text}</p>
        <span
          className={`rounded-sm border-2 border-ink px-1.5 font-mono text-xs font-bold uppercase ${item.status === "needs_owner" ? "bg-red" : "bg-paper"}`}
        >
          {statusLabel(item.status)}
        </span>
      </div>
      {owner ? <p className="mt-1 font-mono text-xs">{owner}</p> : null}
      <ul className="mt-2 space-y-2">
        {item.evidence.map((evidence) => {
          const said = attribution(evidence, sources);
          return (
            <li key={`${evidence.entry_id}:${evidence.quote}`}>
              <figure className="relative ml-3 rounded-md border-2 border-ink bg-paper px-3 py-2 text-sm shadow-comic-sm before:absolute before:top-3 before:-left-2 before:size-3 before:rotate-45 before:border-b-2 before:border-l-2 before:border-ink before:bg-paper">
                <blockquote>“{evidence.quote}”</blockquote>
                {said ? (
                  <figcaption className="mt-1 font-mono text-xs text-muted-foreground">
                    {said}
                  </figcaption>
                ) : null}
              </figure>
            </li>
          );
        })}
      </ul>
    </li>
  );
}

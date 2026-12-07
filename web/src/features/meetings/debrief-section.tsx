import { useMutation, useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { readDebriefArtifactOptions, submitDebriefMutation } from "@/api/@tanstack/react-query.gen";
import type { DebriefItem, DebriefReport, DebriefView } from "@/api/types.gen";
import { ErrorPanel, LoadingPanel, Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { asApiError } from "@/lib/api-error";
import { groupItems, statusLabel } from "./debrief-groups";

const POLL_MS = 5000;

const NOTICES: Record<DebriefView["status"], string | undefined> = {
  available: undefined,
  missing: "No debrief yet.",
  stale: "The meeting record changed after this debrief was written.",
  invalid: "The stored debrief could not be read.",
  source_expired: "The meeting record is gone, so no debrief can be written.",
};

export function DebriefSection({ meetingId }: { meetingId: string }) {
  const [queued, setQueued] = useState(false);
  const debrief = useQuery({
    ...readDebriefArtifactOptions({ path: { meeting_id: meetingId } }),
    refetchInterval: (query) =>
      queued && query.state.data?.status !== "available" ? POLL_MS : false,
  });
  const write = useMutation({
    ...submitDebriefMutation(),
    onSuccess: () => setQueued(true),
  });
  if (debrief.isPending) {
    return <LoadingPanel label="Reading the debrief" />;
  }
  if (debrief.isError) {
    return <ErrorPanel error={debrief.error} />;
  }
  const { status, report } = debrief.data;
  const notice = NOTICES[status];
  const canWrite = status !== "source_expired";
  const waiting = queued && status !== "available";
  return (
    <Panel title="Debrief" tag={report ? `${report.items.length} items` : "Debrief"}>
      {notice ? <p className="mb-4 font-bold">{notice}</p> : null}
      {report ? <Report report={report} /> : null}
      {canWrite && status !== "available" ? (
        <div className="mt-4 flex flex-wrap items-center gap-3">
          <Button
            disabled={write.isPending || waiting}
            onClick={() =>
              write.mutate({ path: { meeting_id: meetingId }, body: { force: report !== null } })
            }
          >
            {report ? "Rewrite the debrief" : "Write the debrief"}
          </Button>
          {waiting ? (
            <span role="status" className="label-tag">
              Writing, this takes a minute
            </span>
          ) : null}
        </div>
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
              <Item key={`${item.kind}-${item.text}`} item={item} />
            ))}
          </ul>
        </section>
      ))}
    </div>
  );
}

function Item({ item }: { item: DebriefItem }) {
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
        {item.evidence.map((evidence) => (
          <li key={evidence.entry_id}>
            <blockquote className="relative ml-3 rounded-md border-2 border-ink bg-paper px-3 py-2 text-sm shadow-comic-sm before:absolute before:top-3 before:-left-2 before:size-3 before:rotate-45 before:border-b-2 before:border-l-2 before:border-ink before:bg-paper">
              “{evidence.quote}”
            </blockquote>
          </li>
        ))}
      </ul>
    </li>
  );
}

import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  readChiefOfStaffBriefOptions,
  readChiefOfStaffBriefQueryKey,
  setActionItemStateMutation,
} from "@/api/@tanstack/react-query.gen";
import type { BriefItemView } from "@/api/types.gen";
import { EvidenceQuote, StatusPill, saidAt, speaker } from "@/components/evidence";
import { ErrorPanel, LoadingPanel, Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { asApiError } from "@/lib/api-error";

export function ChiefOfStaffBrief({ twinId, meetingId }: { twinId: string; meetingId?: string }) {
  const queryClient = useQueryClient();
  const options = {
    path: { twin_id: twinId },
    query: meetingId ? { meeting_id: meetingId } : undefined,
  };
  const brief = useQuery(readChiefOfStaffBriefOptions(options));
  const setState = useMutation({
    ...setActionItemStateMutation(),
    onSuccess: () => {
      void queryClient.invalidateQueries({ queryKey: readChiefOfStaffBriefQueryKey(options) });
    },
  });
  if (brief.isPending) {
    return <LoadingPanel label="Reading your brief" />;
  }
  if (brief.isError) {
    return <ErrorPanel error={brief.error} />;
  }
  const data = brief.data;
  const gaps = data.coverage.filter((row) => row.debrief !== "available");
  const toggle = (item: BriefItemView) =>
    setState.mutate({
      path: { meeting_id: item.meeting_id, record_id: item.record_id },
      body: { state: item.lifecycle_state === "done" ? "open" : "done" },
    });
  const sections = [
    { title: "Action items", items: data.action_items, toggleable: true },
    { title: "Decisions", items: data.decisions, toggleable: false },
    { title: "Open questions", items: data.open_questions, toggleable: false },
  ];
  return (
    <Panel title="Before the meeting" tag="Chief of staff">
      {data.corrupt_meetings.length > 0 ? (
        <p className="mb-4 font-bold">
          Follow-through state couldn&apos;t be read for {data.corrupt_meetings.join(", ")}; those
          items are shown as open.
        </p>
      ) : null}
      {setState.error ? (
        <p role="alert" className="mb-4 font-bold text-red-text">
          {asApiError(setState.error).message}
        </p>
      ) : null}
      {sections.every((section) => section.items.length === 0) ? (
        <p>Nothing is open. Your twin is caught up.</p>
      ) : (
        <div className="space-y-6">
          {sections
            .filter((section) => section.items.length > 0)
            .map((section) => (
              <section key={section.title} className="space-y-3">
                <h3 className="text-base">{section.title}</h3>
                <ul className="space-y-4">
                  {section.items.map((item) => (
                    <BriefItemRow
                      key={item.record_id}
                      item={item}
                      canToggle={section.toggleable}
                      toggling={setState.isPending}
                      onToggle={() => toggle(item)}
                    />
                  ))}
                </ul>
              </section>
            ))}
        </div>
      )}
      {gaps.length > 0 ? (
        <div className="mt-4 space-y-1">
          {gaps.map((gap) => (
            <p key={gap.meeting_id} className="font-mono text-xs text-muted-foreground">
              No usable debrief for meeting {gap.meeting_id} ({gap.debrief}).
            </p>
          ))}
        </div>
      ) : null}
    </Panel>
  );
}

function BriefItemRow({
  item,
  canToggle,
  toggling,
  onToggle,
}: {
  item: BriefItemView;
  canToggle: boolean;
  toggling: boolean;
  onToggle: () => void;
}) {
  const owner = [item.assignee_claim, item.due_text].filter(Boolean).join(" · ");
  return (
    <li className="rounded-md border-2 border-ink bg-cream p-3">
      <div className="flex flex-wrap items-start gap-2">
        <p className="flex-1 font-bold">{item.text}</p>
        <StatusPill status={item.status} />
        {canToggle ? (
          <Button size="sm" variant="outline" disabled={toggling} onClick={onToggle}>
            {item.lifecycle_state === "done" ? "Reopen" : "Mark done"}
          </Button>
        ) : null}
      </div>
      {owner ? <p className="mt-1 font-mono text-xs">{owner}</p> : null}
      <p className="mt-1 font-mono text-xs">
        From{" "}
        <Link
          to="/meetings/$meetingId"
          params={{ meetingId: item.meeting_id }}
          className="font-bold underline underline-offset-4"
        >
          meeting {item.meeting_id}
        </Link>
      </p>
      <ul className="mt-2 space-y-2">
        {item.evidence.map((evidence) => (
          <li key={`${evidence.entry_id}:${evidence.quote}`}>
            <EvidenceQuote
              quote={evidence.quote}
              said={`${speaker(evidence.source_kind, evidence.participant_id)} · ${saidAt(evidence.at)}`}
            />
          </li>
        ))}
      </ul>
    </li>
  );
}

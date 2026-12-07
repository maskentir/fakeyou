import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "@tanstack/react-router";
import {
  approveOwnerModelProposalMutation,
  listOwnerModelProposalsOptions,
  listOwnerModelProposalsQueryKey,
  readOwnerModelQueryKey,
  rejectOwnerModelProposalMutation,
} from "@/api/@tanstack/react-query.gen";
import type { OwnerModelRevisionView } from "@/api/types.gen";
import { EvidenceQuote } from "@/components/evidence";
import { Panel } from "@/components/panels";
import { Button } from "@/components/ui/button";
import { asApiError } from "@/lib/api-error";
import { CONFIDENCE, DISCLOSURE, KINDS } from "./owner-model-labels";

export function ProposalsPanel({ twinId }: { twinId: string }) {
  const proposals = useQuery(listOwnerModelProposalsOptions({ path: { twin_id: twinId } }));
  const queryClient = useQueryClient();
  const settle = () => {
    void queryClient.invalidateQueries({
      queryKey: listOwnerModelProposalsQueryKey({ path: { twin_id: twinId } }),
    });
    void queryClient.invalidateQueries({
      queryKey: readOwnerModelQueryKey({ path: { twin_id: twinId } }),
    });
  };
  const approve = useMutation({ ...approveOwnerModelProposalMutation(), onSettled: settle });
  const reject = useMutation({ ...rejectOwnerModelProposalMutation(), onSettled: settle });
  const failed = approve.error ?? reject.error;
  const busy = approve.isPending || reject.isPending || proposals.isFetching;
  if (proposals.isError) {
    return (
      <p role="alert" className="font-bold text-red-text">
        Proposals could not be read: {asApiError(proposals.error).message}
      </p>
    );
  }
  if (!proposals.data || proposals.data.length === 0) {
    return null;
  }
  return (
    <Panel tag="Needs you" title="Learned from your meetings" className="bg-lime">
      <p className="mb-4 max-w-prose">
        The twin heard these in meetings. Nothing is added until you approve it.
      </p>
      {failed ? (
        <p role="alert" className="mb-3 font-bold">
          {asApiError(failed).message}
        </p>
      ) : null}
      <ul className="space-y-4">
        {proposals.data.map((proposal) => (
          <Proposal
            key={proposal.revision_id}
            proposal={proposal}
            busy={busy}
            onApprove={() => {
              approve.reset();
              reject.reset();
              approve.mutate({ path: { twin_id: twinId, revision_id: proposal.revision_id } });
            }}
            onReject={() => {
              approve.reset();
              reject.reset();
              reject.mutate({ path: { twin_id: twinId, revision_id: proposal.revision_id } });
            }}
          />
        ))}
      </ul>
    </Panel>
  );
}

function Proposal({
  proposal,
  busy,
  onApprove,
  onReject,
}: {
  proposal: OwnerModelRevisionView;
  busy: boolean;
  onApprove: () => void;
  onReject: () => void;
}) {
  return (
    <li className="comic-panel space-y-3 p-4">
      <div className="flex flex-wrap items-center gap-2 font-mono text-xs font-bold uppercase">
        <span className="label-tag">{KINDS[proposal.kind].one}</span>
        <span>{proposal.topic}</span>
        <span className="rounded-sm border-2 border-ink bg-paper px-1.5">
          {CONFIDENCE[proposal.confidence]}
        </span>
        <span
          className={`rounded-sm border-2 border-ink px-1.5 ${proposal.disclosure === "owner_only" ? "bg-ink text-lime" : "bg-lime"}`}
        >
          {DISCLOSURE[proposal.disclosure]}
        </span>
        {proposal.meeting_id ? (
          <Link
            to="/meetings/$meetingId"
            params={{ meetingId: proposal.meeting_id }}
            className="ml-auto underline underline-offset-4"
          >
            From the meeting
          </Link>
        ) : null}
      </div>
      <p className="text-lg font-bold">{proposal.statement}</p>
      <ul className="space-y-2">
        {proposal.evidence.map((evidence) => (
          <li key={`${evidence.entry_id}:${evidence.quote}`}>
            <EvidenceQuote quote={evidence.quote} />
          </li>
        ))}
      </ul>
      <div className="flex flex-wrap gap-3">
        <Button size="sm" disabled={busy} onClick={onApprove}>
          Approve
        </Button>
        <Button size="sm" variant="outline" disabled={busy} onClick={onReject}>
          Reject
        </Button>
      </div>
    </li>
  );
}

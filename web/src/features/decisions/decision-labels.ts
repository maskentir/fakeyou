import type { DecisionRecordView, DigestRelationView } from "@/api/types.gen";
import { STATUSES } from "@/components/evidence";

export type Kind = DecisionRecordView["kind"];
export type Status = DecisionRecordView["status"];

export const KINDS: Record<Kind, string> = {
  owner_decision: "Your decision",
  decision_claim: "Decision",
  action_item: "Action item",
  open_question: "Open question",
  proposal: "Proposal",
};

export const RELATIONSHIPS: Record<DigestRelationView["relationship"], string> = {
  related_discussion: "Related",
  potential_contradiction: "May contradict",
  potential_supersession: "May replace",
  no_established_relationship: "Unrelated",
};

export function isKind(value: unknown): value is Kind {
  return typeof value === "string" && value in KINDS;
}

export function isStatus(value: unknown): value is Status {
  return typeof value === "string" && value in STATUSES;
}

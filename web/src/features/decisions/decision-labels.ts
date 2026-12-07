import type { DecisionRecordView, DigestRelationView } from "@/api/types.gen";

export type Kind = DecisionRecordView["kind"];
export type Status = DecisionRecordView["status"];
export type Relationship = DigestRelationView["relationship"];

export const KINDS: Record<Kind, string> = {
  owner_decision: "Your decision",
  decision_claim: "Decision",
  action_item: "Action item",
  open_question: "Open question",
  proposal: "Proposal",
};

export const STATUSES: Record<Status, string> = {
  stated: "Stated",
  proposed: "Proposed",
  needs_owner: "Needs you",
  uncertain: "Unclear",
};

export const RELATIONSHIPS: Record<Relationship, string> = {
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

const SAID_AT = new Intl.DateTimeFormat(undefined, {
  day: "numeric",
  month: "short",
  hour: "2-digit",
  minute: "2-digit",
});

export function saidAt(iso: string): string {
  return SAID_AT.format(new Date(iso));
}

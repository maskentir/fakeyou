import type { OwnerModelRevisionView } from "@/api/types.gen";

export type ItemKind = OwnerModelRevisionView["kind"];

export const KIND_ORDER: ItemKind[] = [
  "position",
  "decision_rule",
  "preference",
  "fact",
  "style_example",
];

export const KINDS: Record<ItemKind, { one: string; many: string; hint: string }> = {
  position: {
    one: "Position",
    many: "Positions",
    hint: "Where you stand on a question.",
  },
  decision_rule: {
    one: "Decision rule",
    many: "Decision rules",
    hint: "How you decide when a case comes up.",
  },
  preference: {
    one: "Preference",
    many: "Preferences",
    hint: "What you would rather have, all else equal.",
  },
  fact: { one: "Fact", many: "Facts", hint: "Something true, from a moment on." },
  style_example: {
    one: "Style example",
    many: "Style examples",
    hint: "How you would say it, word for word.",
  },
};

export const CONFIDENCE: Record<OwnerModelRevisionView["confidence"], string> = {
  firm: "Firm",
  leaning: "Leaning",
};

export const DISCLOSURE: Record<OwnerModelRevisionView["disclosure"], string> = {
  room_speakable: "Can be said in meetings",
  owner_only: "Only for you",
};

export const SOURCES: Record<OwnerModelRevisionView["source"], string> = {
  owner: "You wrote it",
  import: "Imported from the persona",
  debrief: "Learned from a meeting",
};

export const STATUS: Record<OwnerModelRevisionView["status"], string> = {
  proposed: "Proposed",
  approved: "Approved",
  rejected: "Rejected",
  retired: "Retired",
  forgotten: "Forgotten",
};

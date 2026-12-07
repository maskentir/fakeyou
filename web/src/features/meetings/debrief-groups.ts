import type { DebriefItem } from "@/api/types.gen";

export type DebriefGroup = { title: string; items: DebriefItem[] };

const GROUPS: { title: string; kinds: DebriefItem["kind"][] }[] = [
  { title: "Decisions", kinds: ["owner_decision", "decision_claim"] },
  { title: "Action items", kinds: ["action_item"] },
  { title: "Open questions", kinds: ["open_question"] },
  { title: "Proposals", kinds: ["proposal"] },
];

const STATUSES: Record<DebriefItem["status"], string> = {
  stated: "Stated",
  proposed: "Proposed",
  needs_owner: "Needs you",
  uncertain: "Unclear",
};

export function groupItems(items: DebriefItem[]): DebriefGroup[] {
  return GROUPS.map(({ title, kinds }) => ({
    title,
    items: items.filter((item) => kinds.includes(item.kind)),
  })).filter((group) => group.items.length > 0);
}

export function statusLabel(status: DebriefItem["status"]): string {
  return STATUSES[status];
}

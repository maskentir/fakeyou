import type { MeView, OwnerModelRevisionView } from "@/api/types.gen";

export const ME: MeView = {
  account: {
    account_id: "acct_1",
    email: "rani@example.com",
    display_name: "Rani",
    is_admin: false,
    signed_in: true,
    created_at: "2026-12-01T00:00:00Z",
    last_login_at: null,
  },
  twins: [
    { twin_id: "twin_1", display_name: "Rani's notetaker", created_at: "2026-12-01T00:00:00Z" },
  ],
  meeting_language: "en",
};

export function item(
  id: string,
  overrides: Partial<OwnerModelRevisionView> = {},
): OwnerModelRevisionView {
  return {
    item_id: id,
    revision_id: `rev_${id}`,
    revision: 1,
    kind: "position",
    topic: `Topic ${id}`,
    statement: `Statement ${id}`,
    reason: null,
    confidence: "firm",
    disclosure: "room_speakable",
    source: "owner",
    status: "approved",
    evidence: [],
    meeting_id: null,
    model_version: 1,
    created_at: "2026-12-02T09:00:00Z",
    decided_at: "2026-12-02T09:00:00Z",
    valid_at: null,
    ...overrides,
  };
}

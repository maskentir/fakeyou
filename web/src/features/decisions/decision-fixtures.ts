import type {
  DecisionDigestView,
  DecisionLineageView,
  DecisionRecordView,
  DecisionRegisterView,
  LineageSuggestionView,
} from "@/api/types.gen";

export function record(
  id: string,
  overrides: Partial<DecisionRecordView> = {},
): DecisionRecordView {
  return {
    record_id: id,
    kind: "decision_claim",
    status: "stated",
    text: `Decision ${id}`,
    assignee_claim: null,
    due_text: null,
    authority: "meeting_claim",
    owner_approved: false,
    review_status: "unreviewed",
    owner_id: "acct_1",
    twin_id: "twin_1",
    meeting_id: "cal_1",
    meeting_created_at: "2026-12-08T09:00:00Z",
    generated_at: "2026-12-08T11:00:00Z",
    evidence: [
      {
        entry_id: `e-${id}`,
        quote: `We agreed on ${id}.`,
        participant_id: "rina",
        source_kind: "participant",
        attribution: "recorded_label",
        at: "2026-12-08T09:15:00Z",
      },
    ],
    ...overrides,
  };
}

export function register(
  ids: string[],
  overrides: Partial<DecisionRegisterView> = {},
): DecisionRegisterView {
  return {
    records: ids.map((id) => record(id)),
    meetings: [],
    next_cursor: null,
    ...overrides,
  };
}

export const DIGEST: DecisionDigestView = {
  since: "2026-12-01T00:00:00Z",
  until: "2026-12-08T00:00:00Z",
  owner_approved: false,
  records: [record("a"), record("b")],
  needs_owner: [record("b", { status: "needs_owner" })],
  conflicts: [
    {
      earlier: record("old", { text: "Keep billing on MySQL" }),
      later: record("new", { text: "Move billing to Postgres" }),
      relationship: "potential_contradiction",
      source: "machine_suggested",
    },
  ],
  changes: [],
  pending_review: [],
  meetings: [],
};

const ACCOUNTING = {
  invalidated: 0,
  no_established_relationship: 0,
  not_compared: 0,
  potential_contradiction: 0,
  potential_supersession: 0,
  related_discussion: 0,
  unresolved: 0,
};

export function lineage(overrides: Partial<DecisionLineageView> = {}): DecisionLineageView {
  return {
    record: record("new", { meeting_id: "cal_2", text: "Move billing to Postgres" }),
    comparisons: [],
    suggestions: [],
    meetings: [],
    next_cursor: null,
    accounting: ACCOUNTING,
    suggestion_accounting: { accepted: 0, invalidated: 0, pending: 0, rejected: 0, unresolved: 0 },
    ...overrides,
  };
}

export function suggestion(overrides: Partial<LineageSuggestionView> = {}): LineageSuggestionView {
  const other = record("old", { text: "Keep billing on MySQL", meeting_id: "cal_1" });
  return {
    suggestion_id: "sug_1",
    relationship: "potential_supersession",
    direction: "incoming",
    earlier_record_id: other.record_id,
    later_record_id: "new",
    other,
    earlier_evidence: [],
    later_evidence: [],
    method: "machine_suggested",
    classifier: {
      model: "demo",
      provider: "demo",
      prompt_version: "lineage-classifier/v3",
      retrieval: "embedding",
      validator_version: "v3",
    },
    generated_at: "2026-12-08T12:00:00Z",
    revision: "rev_1",
    review_status: "pending",
    reviewed_at: null,
    authority: "derived_candidate",
    owner_approved: false,
    ...overrides,
  };
}

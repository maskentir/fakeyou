import type {
  AgedRecordView,
  DecisionDigestView,
  DecisionIntelligenceView,
  DecisionLineageView,
  DecisionRecordView,
  DecisionRegisterView,
  IntelligenceRelationView,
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

export function agedRecord(id: string, overrides: Partial<AgedRecordView> = {}): AgedRecordView {
  return {
    ...record(id),
    age_days: 6,
    age_bucket: "0_7",
    may_be_replaced_by_record_ids: [],
    may_replace_record_ids: [],
    ...overrides,
  };
}

export function intelligenceRelation(
  earlier: string,
  later: string,
  overrides: Partial<IntelligenceRelationView> = {},
): IntelligenceRelationView {
  return {
    relationship: "potential_supersession",
    source: "owner_curated",
    review: "curated",
    earlier: record(earlier),
    later: record(later),
    suggestion_id: null,
    sidecar_revision: "rev_1",
    stored_at: "2026-12-08T11:00:00Z",
    ...overrides,
  };
}

export const INTELLIGENCE: DecisionIntelligenceView = {
  as_of: "2026-12-08T12:00:00Z",
  since: "2026-12-01T00:00:00Z",
  owner_approved: false,
  needs_owner: {
    total: 1,
    subtotals: [
      { bucket: "over_90", total: 0 },
      { bucket: "31_90", total: 0 },
      { bucket: "8_30", total: 0 },
      { bucket: "0_7", total: 1 },
      { bucket: "unknown", total: 0 },
    ],
    items: [agedRecord("b", { text: "Decision b", status: "needs_owner" })],
    next_cursor: null,
  },
  current_claims: {
    total: 2,
    subtotals: [
      { bucket: "over_90", total: 0 },
      { bucket: "31_90", total: 1 },
      { bucket: "8_30", total: 0 },
      { bucket: "0_7", total: 1 },
      { bucket: "unknown", total: 0 },
    ],
    items: [
      agedRecord("a", {
        text: "Decision a",
        age_days: 40,
        age_bucket: "31_90",
        may_be_replaced_by_record_ids: ["c"],
      }),
      agedRecord("c", {
        text: "Decision c",
        age_days: 2,
        age_bucket: "0_7",
        may_replace_record_ids: ["a"],
      }),
    ],
    next_cursor: null,
  },
  unclear: {
    total: 0,
    subtotals: [
      { bucket: "over_90", total: 0 },
      { bucket: "31_90", total: 0 },
      { bucket: "8_30", total: 0 },
      { bucket: "0_7", total: 0 },
      { bucket: "unknown", total: 0 },
    ],
    items: [],
    next_cursor: null,
  },
  changes: {
    total_links: 1,
    items: [intelligenceRelation("a", "c")],
    next_cursor: null,
  },
  conflicts: {
    total_links: 1,
    items: [
      intelligenceRelation("old", "new", {
        relationship: "potential_contradiction",
        source: "machine_suggested",
        review: "pending",
        suggestion_id: "sug_1",
      }),
    ],
    next_cursor: null,
  },
  pending_review: {
    total_links: 1,
    items: [
      intelligenceRelation("old", "new", {
        relationship: "potential_contradiction",
        source: "machine_suggested",
        review: "pending",
        suggestion_id: "sug_1",
      }),
    ],
    next_cursor: null,
  },
  records: {
    meetings: 2,
    available: 2,
    source_expired: 0,
    stale: 0,
    missing: 0,
    invalid: 0,
    unknown_meeting_time: 0,
    future_meeting_time: 0,
    source_limitations: [],
    complete: true,
  },
  relations: {
    meetings: 2,
    curated_available: 2,
    curated_missing: 0,
    curated_invalid: 0,
    suggestions_available: 2,
    suggestions_missing: 0,
    suggestions_invalid: 0,
    current: 2,
    invalidated: 0,
    unresolved: 0,
    pending: 1,
    accepted: 0,
    rejected: 0,
    displayed_elsewhere: 0,
    lineage_enabled: false,
    comparison_window_meetings: 20,
    comparison_window_records: 200,
    status: "partial",
  },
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

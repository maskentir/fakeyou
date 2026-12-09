import type { DebriefReport, DebriefView, ForgetView, SessionView } from "@/api/types.gen";

export const SESSION: SessionView = {
  meeting_id: "cal_1",
  title: "Weekly eng sync",
  phase: "ended",
  desired_state: "stopped",
  snapshot_sha256: "sha",
  owner_id: "acct_1",
  twin_id: "twin_1",
  created_at: "2026-12-08T09:00:00Z",
  trace_id: null,
  terminal_reason: "ended_by_host",
  detail: null,
};

export const LIVE: SessionView = {
  ...SESSION,
  meeting_id: "cal_2",
  title: null,
  phase: "active",
  desired_state: "joined",
  terminal_reason: null,
  created_at: "2026-12-08T10:00:00Z",
};

export const REPORT: DebriefReport = {
  schema_version: "meeting_debrief/v1",
  owner_id: "acct_1",
  twin_id: "twin_1",
  meeting_id: "cal_1",
  record_sha256: "sha",
  context_sha256: null,
  generated_at: "2026-12-08T11:00:00Z",
  provider: "test",
  model: "test",
  source_count: 2,
  chunk_count: 1,
  status: "completed",
  review_status: "unreviewed",
  items: [
    {
      kind: "decision_claim",
      text: "Move billing to Postgres 19",
      status: "stated",
      evidence: [{ entry_id: "e1", quote: "Let's move billing to Postgres 19 this quarter." }],
    },
    {
      kind: "action_item",
      text: "Write the migration plan",
      status: "needs_owner",
      assignee_claim: "Rina",
      due_text: "Friday",
      evidence: [{ entry_id: "e2", quote: "Rina, can you write the plan by Friday?" }],
    },
  ],
  findings: [],
  evidence_sources: [
    {
      id: "e2",
      text: "Rina, can you write the plan by Friday?",
      kind: "participant",
      participant_id: "rina",
      at: "2026-12-08T09:20:00Z",
    },
  ],
  source_limitations: [],
};

export const DEBRIEF_MISSING: DebriefView = {
  status: "missing",
  review_status: "unreviewed",
  cached: false,
  report: null,
  record_available: true,
  writing: false,
  job_id: null,
  job_status: null,
};

export const FORGOTTEN: ForgetView = {
  browser_profile_removed: true,
  complete: true,
  journal_files_removed: 1,
  record_removed: true,
  removed_episodes: 3,
  stages: [],
  status_removed: true,
};

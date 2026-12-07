import type {
  AccountView,
  JoinReport,
  MeView,
  TokenView,
  TwinView,
  UsageView,
} from "@/api/types.gen";

export function account(id: string, overrides: Partial<AccountView> = {}): AccountView {
  return {
    account_id: id,
    email: `${id}@example.com`,
    display_name: `Name ${id}`,
    is_admin: false,
    signed_in: true,
    created_at: "2026-12-01T00:00:00Z",
    last_login_at: "2026-12-07T09:00:00Z",
    ...overrides,
  };
}

export const ME: MeView = {
  account: account("acct_1", { email: "rani@example.com", display_name: "Rani" }),
  twins: [
    { twin_id: "twin_1", display_name: "Rani's notetaker", created_at: "2026-12-01T00:00:00Z" },
  ],
  meeting_language: "en",
};

export const ADMIN_ME: MeView = {
  ...ME,
  account: { ...ME.account, is_admin: true },
};

export function twin(id: string, overrides: Partial<TwinView> = {}): TwinView {
  return {
    twin_id: id,
    display_name: `Twin ${id}`,
    created_at: "2026-12-01T00:00:00Z",
    ...overrides,
  };
}

export function token(id: string, overrides: Partial<TokenView> = {}): TokenView {
  return {
    token_id: id,
    name: `Token ${id}`,
    created_at: "2026-12-02T09:00:00Z",
    last_used_at: null,
    revoked_at: null,
    ...overrides,
  };
}

export const USAGE: UsageView = {
  day: "2026-12-08",
  limited: true,
  items: [
    { kind: "meeting", used: 2, limit: 5 },
    { kind: "debrief", used: 1, limit: 10 },
    { kind: "answer", used: 0, limit: 20 },
    { kind: "lineage", used: 0, limit: 5 },
    { kind: "ingestion", used: 0, limit: 5 },
    { kind: "reembed", used: 3, limit: 3 },
  ],
};

export const REPORT: JoinReport = {
  days: 7,
  attempts: 10,
  admitted: 8,
  waiting: 1,
  withdrawn: 0,
  not_admitted: { denied_by_host: 1, something_new: 1 },
  admission_rate: 0.8,
  time_to_admission: { count: 8, p50_seconds: 42, p95_seconds: 125 },
  lateness_after_scheduled_start: { count: 6, p50_seconds: 30, p95_seconds: 90 },
};

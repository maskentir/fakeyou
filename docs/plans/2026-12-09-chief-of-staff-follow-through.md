# Chief of staff: pre-meeting briefs and action-item follow-through

**Status: proposed for owner approval.** Merging this note approves the first
workflow, its surface, and its non-goals. It implements nothing.

## Why this exists

After a meeting, Fakeyou writes a debrief with action items and open
questions and stops there. Nothing prepares the owner before the next
meeting, tracks whether an action item was done, or resurfaces an unresolved
decision when it matters again. "Engineering chief of staff" is a README
ambition lane promoted to a work item in #382. The follow-through loop is
the missing half of the product's stated direction: trustworthy history of
what was decided, by whom, on what evidence — used, not just stored.

## Current state (main @fa218497)

- Debrief items are evidence-backed claims, not lifecycle objects:
  `DebriefItem` carries kind (`action_item`, `open_question`,
  `decision_claim`, `proposal`, `owner_decision`), an epistemic status
  (`stated` / `proposed` / `needs_owner` / `uncertain`), mandatory evidence
  quotes, free-text `assignee_claim`/`due_text` quotations, and an
  `approval_claim` backfilled later. There is no open/done state, no due
  date, and no item id inside the report — the decisions register derives
  a stable `record_id` per item externally (below).
- `fakeyou brief` is a different artifact: a twin-facing `MeetingBrief`
  drafted by an LLM call from Graphiti memory search, objective ids from
  the most recent debrief, and the frozen owner model. It touches no
  register, calendar, or action items, and this design does not reuse its
  draft/open-question helpers. The web app has calendar/upcoming and
  meetings pages plus the decisions register, but no surface joins them
  into "here is what is still open before this meeting".
- Serving is read-only (`GET` debrief only), and no code path lets anyone
  mark an item done. Reports *are* rewritten by two writers — debrief
  generation (including forced regeneration) and owner-triggered approval
  backfill, which rewrites `approval_claim` in place under lock — and
  neither writes lifecycle state. That serving-read-only property, plus a
  lifecycle key that survives backfill (below), is the safety base this
  design builds on.

## Decision: first workflow

**Option (a), narrowed:** an automatic pre-meeting brief rendered on the
existing upcoming-meeting page, fed by a minimal owner-only action-item
lifecycle. Options (b) a standalone tracker page and (c) a post-meeting
digest page are deferred; the upcoming page already exists and is where
resurfacing matters.

### Action-item lifecycle (the only new state)

- Each debrief action item is keyed by the register's existing
  `record_id`: `short_digest` of `[owner_id, twin_id, meeting_id, item
  dump excluding approval_claim]`. Because the digest covers the full item
  (kind, epistemic status, text, evidence, assignee/due claims), a
  regeneration that flips status or changes assignee/due produces a new
  key instead of silently reattaching state, and approval backfill —
  which only rewrites `approval_claim` — never orphans it. What still
  orphans state: rephrased text or changed evidence sets, speaker
  correction changing extraction participant ids, record growth shifting
  chunk boundaries, and twin evidence ids being record line numbers.
  Force regeneration is in general not reproducible (no pinned
  temperature/seed; a fallback model may contribute while the report names
  the configured primary). Orphaned entries simply never surface —
  documented v1 limitation, preferable to index-based keys.
- Lifecycle state is exactly `open` (default) or `done`, plus who/when it
  was last set, stored outside the debrief report. The only write path is
  one owner-scoped POST action (the API has no PATCH anywhere; owner
  mutations are scoped POSTs like owner-model approve/reject): it resolves
  the item's meeting scope against the caller (`owner_id` must own the
  meeting, foreign items answer 404 exactly like the debrief read path).
  The twin, debrief worker, approval backfill, and background jobs have no
  write path to it. Lifecycle rows are purged with the meeting on forget,
  like the owner-model store's forget path.
- Assignees and due dates remain quoted claims from the debrief
  (`assignee_claim`/`due_text`) rendered as claims with their evidence —
  never promoted to structured assignments the record does not support.

### The brief itself (deterministic assembly, no model call)

For the selected upcoming event (a calendar row with a `meeting_id`), the
page assembles server-side from existing records in one register scan plus
the lifecycle join — not a per-meeting GET loop — scoped to the calendar's
twin, with disjoint sections by kind:

- action items (`action_item`, lifecycle `open` from earlier meetings),
  each rendered with its epistemic status, evidence quote, and source
  meeting link;
- unresolved decisions (`decision_claim` / `owner_decision` with status
  `needs_owner` or `uncertain`), likewise cited;
- open questions (`open_question` with status `needs_owner` or
  `uncertain`), likewise cited;
- nothing else (`proposal` items are not surfaced in v1). Items without
  evidence do not exist in the schema today (`evidence` requires at least
  one ref), and anything the assembly cannot cite is dropped, never
  paraphrased into the brief. Meetings whose debriefs are not servable are
  shown as coverage gaps, not silently skipped. V1 limitations, stated
  plainly: no cross-meeting dedup (the same commitment from two meetings
  surfaces twice, once per source) and no expiry (ancient open items stay
  until marked done or the meeting is forgotten).

No notifications, emails, or external writes of any kind in v1. The brief is
pull-only on the owner's own page.

## Acceptance criteria for the implementation

From #382, unchanged: action items carry an owner-visible open/done state
only the owner can change, with tests proving the twin and background jobs
can never mark an item done, a cross-owner test proving a foreign item
answers 404 and its state is unchanged, and never inventing an assignee or
due date beyond the cited record; the brief is generated only from cited
register, debrief, and calendar records, with offline fixtures proving
unsupported items are dropped rather than paraphrased; lifecycle rows are
purged when their meeting is forgotten; a live session report covers one
real meeting prepared through this workflow with the generated artifact
linked as evidence.

## Explicitly not authorized

No messages or notifications to anyone outside the web app; no writing to
external trackers or calendars; no marking work done on a person's behalf;
no model-generated briefing prose in v1 (assembly is deterministic so every
line traces to a cited record); no provider spend beyond approved offline
evaluation.

## Approval requested

Merging this note approves workflow (a) as scoped above — upcoming-page
brief plus minimal owner-only lifecycle — over (b) and (c). If the owner
prefers a different first workflow, that choice should be recorded on the PR
discussion before merge.

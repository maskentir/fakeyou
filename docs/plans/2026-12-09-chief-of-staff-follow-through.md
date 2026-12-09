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
  quotes, and free-text `assignee_claim`/`due_text` quotations. There is no
  open/done state, no due date, and no item id — items are identified only
  by their content inside an immutable report.
- `fakeyou brief` prepares a pre-meeting brief file locally for the twin;
  the web app has calendar/upcoming and meetings pages plus the decisions
  register, but no surface joins them into "here is what is still open
  before this meeting".
- No code path lets anyone mark an item done, and no background job or twin
  path writes item state (reports are written by the debrief worker and
  read back read-only). That read-only property is the safety base this
  design builds on.

## Decision: first workflow

**Option (a), narrowed:** an automatic pre-meeting brief rendered on the
existing upcoming-meeting page, fed by a minimal owner-only action-item
lifecycle. Options (b) a standalone tracker page and (c) a post-meeting
digest page are deferred; the upcoming page already exists and is where
resurfacing matters.

### Action-item lifecycle (the only new state)

- Each debrief action item gets a content-addressed key
  (`meeting_id` + kind + text + evidence entry ids), stable across report
  regenerations that reproduce the same item. Regeneration that rephrases
  an item orphans its lifecycle entry, which then simply never surfaces —
  documented v1 limitation, preferable to index-based keys that silently
  reattach state to a different item.
- Lifecycle state is exactly `open` (default) or `done`, plus who/when it
  was last set. Only the owner principal can change it, through one API
  operation; the twin, debrief worker, and background jobs have no write
  path to it. State lives outside the immutable debrief report so report
  regeneration never rewrites history.
- Assignees and due dates remain quoted claims from the debrief
  (`assignee_claim`/`due_text`) rendered as claims with their evidence —
  never promoted to structured assignments the record does not support.

### The brief itself (deterministic assembly, no model call)

For the selected upcoming meeting, the page assembles from existing records
only:

- still-open action items (lifecycle `open`) from earlier meetings, each
  with its evidence quote and source meeting link;
- unresolved decisions and open questions from the register/debriefs
  (`needs_owner` / `uncertain` items), likewise cited;
- nothing else. Items without evidence do not exist in the schema today
  (`evidence` requires at least one ref), and anything the assembly cannot
  cite is dropped, never paraphrased into the brief.

No notifications, emails, or external writes of any kind in v1. The brief is
pull-only on the owner's own page.

## Acceptance criteria for the implementation

From #382, unchanged: action items carry an owner-visible open/done state
only the owner can change, with tests proving the twin and background jobs
can never mark an item done and never invent an assignee or due date beyond
the cited record; the brief is generated only from cited register, debrief,
and calendar records, with offline fixtures proving unsupported items are
dropped rather than paraphrased; a live session report covers one real
meeting prepared through this workflow with the generated artifact linked as
evidence.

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

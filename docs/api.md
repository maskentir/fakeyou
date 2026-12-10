# API reference

Routes are authenticated with `Authorization: Bearer <token>` using a personal account
token, or with the session cookie that Google sign-in sets (`__Host-fakeyou_session` on https origins, `fakeyou_session` on http loopback origins). Admin routes
need an account with the admin flag. The endpoint list is in the [README](../README.md#api);
the running API serves interactive documentation at `http://127.0.0.1:8000/docs`.
This page describes the behaviour behind the endpoints.

## Calendar

Google sign-in asks for read-only calendar access with offline access. When the person
grants it, the refresh token is stored encrypted and `GET /v1/calendar` shows the
connection; it never returns the token. `PUT /v1/calendar` turns auto-join on or off and
picks the twin that attends (one of the account's own). `DELETE /v1/calendar` forgets
the token; so does `DELETE /v1/me/credentials`. When Google did not return a refresh
token (an earlier consent), sign in through `/v1/auth/google/start?consent=1`.

With auto-join on, the api reads the next `FAKEYOU_CALENDAR__LOOKAHEAD_HOURS` of the
primary calendar every `FAKEYOU_CALENDAR__POLL_SECONDS` and keeps each event that has a
Google Meet link and that the owner organizes or accepted. `FAKEYOU_CALENDAR__JOIN_LEAD_SECONDS`
before an event starts, it starts and joins a session for the calendar twin from its join
profile, under the same ownership checks and account limits as `POST /v1/sessions`; the
session id is derived from the event and its start, so a meeting is never joined twice.
`GET /v1/calendar/meetings` lists what is coming and the outcome of each. A meeting is
settled once it is `joined`, `stopped_by_owner` or `meeting_ended`; until then the scheduler
retries every tick and shows the latest reason it could not join (`no_join_profile`,
`no_twin`, `auto_join_off`, or an error code such as `account.limit_reached`), up to
`FAKEYOU_CALENDAR__LATE_JOIN_SECONDS` after the start. A retry joins the session it already
created instead of starting another. A meeting moved to a new time starts over with a new
session. `POST /v1/calendar/meetings/{event}/skip` leaves one out until the scheduler claims
it for joining. A failed sync is shown as `last_error` on `GET /v1/calendar` and is retried
after `FAKEYOU_CALENDAR__POLL_SECONDS`. One api replica at a time runs the scheduler (a
PostgreSQL advisory lock decides which).

## Join reliability

Every session records when a join was first asked for and when the twin was first
admitted (the `admitted` or `active` phase). `GET /v1/reliability/joins?days=7` (`fakeyou
reliability --days 7`) reports the account's sessions whose join was asked for in that
window: `attempts`, `admitted`, `waiting` (not ended, not yet admitted), `withdrawn` (the
owner stopped or left before admission), `not_admitted` counted by terminal reason (for
example `lobby_timeout_reached`, `denied_by_host`, `browser_failure`), the
`admission_rate` (admitted over admitted plus not admitted), and p50/p95 seconds from the
join request to admission and, for calendar meetings, from the scheduled start to
admission.

## Join profiles

`PUT /v1/twins/{id}/join-profile` stores how a twin joins a meeting nobody starts by hand:
its persona and the session flags (`audio`, `conversation`, `memory`, `wake_phrase`,
`barge_in`, `lobby_timeout`, `duration`, `initial_speech`, the participant switches). It
is checked exactly like `POST /v1/sessions`: the persona must name this owner and twin,
and the flag combinations must hold. The default is a silent notetaker (`audio: true`,
`conversation: false`). Calendar auto-join uses it and skips a meeting when the calendar
twin has none.

## Accounts, twins and tokens

Every twin belongs to one account. A route that names a twin (`/v1/twins/{id}/...`, a
session's `twin_id`, joining a session, chat memory) answers `twin.unknown` (404) when the
twin belongs to another account or does not exist. A retired twin refuses new work
(sessions, joins, owner-model writes, re-embedding) but its owner model can still be read,
exported and forgotten. Retiring a twin stops every session it has not finished, and
re-embedding jobs already queued for it are skipped.
`POST /v1/twins` mints the twin id. `POST /v1/tokens` returns the token secret once; lists
show only names and dates. `DELETE /v1/me/credentials` revokes every token and browser
session of the account, for when a token leaks; issuing a token or session, connecting a
calendar and revoking everything take the same per-account lock, and issuing a token
re-checks under that lock that the credential which asked for it is still live — a token
issued before the revoke is revoked by it, and a revoked credential cannot mint a
replacement while queuing behind it. `GET /v1/me/usage` reports what the
account spent today (UTC) against each daily limit; admin accounts are not metered, and
the view says so.

An admin invites people with `POST /v1/admin/accounts`, which returns a one-time
`invite_url` valid for seven days; send it to the person. Opening it and signing in with
a verified Google account whose email matches the invite binds the account and spends the
code. Without the code, an existing account binds by email only when Google manages that
email (`gmail.com`, or a Workspace domain equal to the email's). An admin account always
needs a Google-managed email, on every sign-in, so a consumer Google account opened on a
company address cannot act as an admin. The last admin cannot lose the admin flag.

## Sessions, live events and debriefs

A session may carry a `title`; calendar sessions take the event's title (blank and
"Untitled" events have none). `GET /v1/sessions/{id}/events` streams a `phase_changed`
event each time the worker stores a phase (joining, lobby, admitted, active, leaving and
the terminal phase), a `transcript.final` for each finalized participant line, and
`twin.speech_started` / `twin.speech_finished` around the twin's sentences (the finished
event carries the words actually written to the meeting audio), then `session_ended`. `GET /v1/sessions/{id}/debrief` reports
whether the meeting record still exists (`record_available`) and whether a debrief job is
queued or running (`writing`). `POST /v1/sessions/{id}/debriefs` answers
`debrief.record_missing` without spending the daily debrief allowance when no record was
kept, and returns `queued` without queueing or charging again while a debrief for that
meeting is already queued or running, such as the one a finished meeting queues itself.

## Decision register and decision lineage

The decision register lists what meeting debriefs recorded: decision claims,
proposals, owner-decision requests, action items and open questions, each with
its meeting, its quotes and the transcript entries they come from. Filter with
`meeting_id`, `twin_id`, `kind` and `status`, and page with `limit` and
`cursor`. Every record is a meeting claim, `owner_approved: false`, whatever it
says about the owner; approvals live only in the owner model. `attribution` is
`recorded_label` when the meeting record names a speaker (a caption name, a
device, a voice match) and `unattributed` when it does not; a recorded label is
not a verified identity. Two items are separate records when anything in them
differs, quotes, assignee or due text included; only an exact repeat collapses.
`meetings` lists every meeting in scope with its debrief status, so a missing or
stale debrief never reads as a meeting without decisions. A `next_cursor` holds
only for the same filters and the same register: another filter is refused with
`cursor_query_mismatch`, a changed debrief or a forgotten meeting with
`cursor_stale`; start again without a cursor.
Forgetting with `keep_record: true` erases the meeting from derived memory, the
graph, and keeps its record and debrief, so it stays in the register;
`keep_record: false` erases it from the register too.

Decision lineage records how two register records from different meetings of
the same owner and twin were compared: `related_discussion`,
`potential_contradiction`, `potential_supersession` or
`no_established_relationship`. Every comparison is a derived candidate,
`authority: derived_candidate`, `review_status: unreviewed`,
`owner_approved: false`; it never approves, resolves or retires either claim,
and both stay in the register unchanged. `no_established_relationship` means
the recorded comparison found none, not that none exists; a pair nobody
compared counts as `not_compared`. The only source today is a curated
document (`method: manual_curated`) published with
`fakeyou decisions import-lineage --file PATH`; it names the later meeting, and
each comparison names an earlier and a later record. The import is refused,
and nothing is written, when a record is unknown or belongs to another owner,
when the two records share a meeting or a twin differs, when a pair repeats or
carries two labels, or when the meetings' `created_at` times do not put the
earlier one strictly first; meeting ids never decide the order. The earlier
record must sit inside the comparison window: the 20 most recent meetings of
the same twin created strictly before the later one with an available debrief,
newest first, then their records in that order up to 200. The document is
validated, bound to a fingerprint of each record's item, quotes, source entries
and meeting time, and written atomically as `decision-lineage.json` beside the
later meeting's debrief. Validation and publication run while holding the
meeting's record lock (`purpose: lineage`), the same lock forget holds: an
import during a forget, a debrief or another import is refused with
`decision_lineage.locked` (409) and writes nothing; a forget during an import is
refused the same way and can be repeated; an import whose meeting was forgotten
first finds no meeting (404) or no usable debrief (`lineage_source_unavailable`)
and never recreates its folder. Each published file has a `revision`, the
first 32 hex characters of the SHA-256 of its bytes, returned by the import and
shown per meeting as `lineage_revision`. Importing the same comparisons again,
in any order, returns `outcome: unchanged` and leaves the file and its
`imported_at` alone. A different document is refused with
`decision_lineage.exists` (409) unless it carries `replaces` set to the current
revision, which yields `outcome: replaced`; any other `replaces` is refused with
`decision_lineage.revision_stale` (409), so of two replacements made from the
same revision only the first lands. An unreadable file has a revision too and is
replaced the same way. A failed write leaves the previous file in place.
`fakeyou decisions lineage RECORD_ID` shows both incoming comparisons (from
earlier meetings) and outgoing ones (to later meetings) with the other record's
full evidence. A comparison whose record was forgotten, changed or left without
an available debrief counts as `unresolved`; one whose record kept its text but
changed its sources or meeting time counts as `invalidated`. Neither is moved to
a similar record. A malformed or altered `decision-lineage.json` serves nothing
and reads as `invalid` in `meetings`. An unknown, forgotten or other owner's
record id answers the same 404. Forgetting the later meeting erases its lineage
with its record.

Machine-suggested lineage lives in a second file beside it,
`decision-lineage-suggestions.json` (`decision_lineage_suggestions/v1`), and
never in `decision-lineage.json`. The same read returns its relationships in a
separate `suggestions` list with `method: machine_suggested`, the classifier
identity (provider, model, prompt and validator versions, retrieval), the cited
evidence entry ids on each side, and the owner's review state (`pending`,
`accepted` or `rejected`). Only related, contradicting and superseding pairs are
stored; pairs the classifier found unrelated are counted in the file's
`unrelated`, and abstentions in `abstained` per reason. `suggestion_accounting` counts them, plus suggestions
that are `invalidated` or `unresolved` by the same rules as curated
comparisons; those are not listed. Each meeting reports `suggestions` and
`suggestions_revision` next to `lineage`. A suggestion is a derived candidate:
`owner_approved` is always false, and accepting one records that the owner
reviewed the relationship, not that any decision was approved.

Suggestions are written only while `FAKEYOU_LINEAGE__ENABLED` is true; it is off.
`POST /v1/decisions/lineage/{meeting_id}/suggest` queues a `suggest_lineage` job
on the `lineage` queue (202 with the job id), and a fresh debrief queues one
itself. With the flag off the endpoint answers `decision_lineage.disabled` (409)
and queues nothing, a debrief queues nothing, and a job already queued finishes
without a model call. The `lineage` worker role (`worker-lineage` in compose) runs
the job. It compares every
claim of the meeting with the earlier claims of the same twin, writes the
suggestions file under the meeting's `lineage` lock, keeps owner reviews that are
still current and replaces pending suggestions.

The owner reviews one suggestion with
`POST /v1/decisions/lineage/{meeting_id}/suggestions/{suggestion_id}` and
`{"review": "accepted" | "rejected", "replaces": <suggestions_revision>}`. The
review holds the meeting's `lineage` lock (`decision_lineage.locked`, 409, while
another operation holds it), refuses a stale revision
(`decision_lineage.revision_stale`, 409) and a suggestion that is no longer
current (`lineage_suggestion_not_current`, 400), and writes the file atomically
with the review time. Repeating the same review is `unchanged` and writes
nothing; a different review replaces the earlier one. An unknown meeting,
suggestion or missing file answers 404.

`GET /v1/decisions/lineage/review-statistics` measures the classifier by the
owner's reviews across all of the owner's meetings, one tally per classifier
identity (provider, model, prompt and validator version, retrieval) and
relationship: `accepted`, `rejected`, `pending` and `stale` (pending, but its
source changed since it was suggested), with `acceptance_rate` =
accepted / (accepted + rejected), `null` before the first review. A review keeps
counting after its source changes, because it judged what was suggested.
`unreadable_suggestion_files` counts suggestion files that fail validation.

Debriefs written before extraction set `approval_claim` leave it unassessed, and
the classifier abstains on every supersession that touches them.
`POST /v1/decisions/lineage/{meeting_id}/approval-flags` queues a
`backfill_approval_flags` job on the `lineage` queue (202 with the job id; 409
`decision_lineage.disabled` while the flag is off). The job sends the items that
lack the flag, with their quotes and the extraction's approval rule, in one
structured call, and writes the answers through the debrief writer under the
meeting's lock. Only `approval_claim` changes: item text, evidence, record ids
and the rest of the debrief stay as they were, and items that already carry a
flag are neither sent nor changed. Output that is unreadable, misses or repeats
an item, or arrives after the debrief changed is refused and nothing is written.

### Asking about decisions

`POST /v1/decisions/ask` with `{"question": "..."}` (1 to 500 characters) answers
from the owner's recorded decisions. The memory embedder ranks every decision
record against the question; the twelve closest go to the debrief model with
their meeting time, quotes, approval flag and the lineage between them (owner
curations, and machine suggestions not rejected, marked as such). The answer is a
few statements, each citing the records it rests on. Statements citing no record
it was given are dropped; when none remain, or the owner has no decisions, the
status is `no_evidence` and nothing is invented. `records` holds every cited
record with its evidence, and `owner_approved` is always `false`: an answer
reports what meetings said, never an approval.
Record embeddings are cached in the API process, so only new records are embedded
for later questions; when no record resembles the question at all, the model is
not called. A blank question is refused (400). Missing answer configuration, a
provider failure and unusable model output answer `provider.unavailable` (503),
never `no_evidence`.
### Decision digest

`GET /v1/decisions/digest?since=&until=` summarises a window of meetings (both
bounds are timezone-aware; the default is the seven days before now, and an empty
window is refused). It calls no model. For meetings created in the window it lists
the meetings, every decision record, the records still `needs_owner`, and the
lineage whose later record falls in the window, from owner curations and from
machine suggestions that are current and not rejected:

- `changes`: supersessions the owner curated or accepted;
- `conflicts`: contradictions, curated or suggested, so a pending one shows here
  as well as under review;
- `pending_review`: machine suggestions still waiting for the owner.

Each relation names its `source` (`owner_curated`, `owner_accepted`,
`machine_suggested`), and `owner_approved` is always `false`.
A pair appears once: when the owner curated it, the curation wins over any
suggestion for the same pair.

## Owner model and persona

The owner model is what the twin may stand behind on the owner's behalf:
positions, preferences, decision rules, style examples, and facts. Owner notes
are owner model facts: a `fact` item with an optional `valid_at`, the moment it
became true. Every change is an append-only revision in PostgreSQL, so earlier
versions stay readable.
Items the owner writes are active at once and bump the model version; items
learned from a debrief arrive as proposals and change nothing until approved.
`owner_only` items are for the owner's eyes and never spoken in a room.
Retiring an item takes it out of the model and keeps its history; forgetting
erases the content of every revision and leaves only a contentless marker, so
model versions never repeat.
A session with a persona and `"conversation": false` is a silent notetaker: the
twin joins, listens and records, never speaks, and its debrief, decisions and
lineage follow as usual. Without a brief it records a minimal meeting context
(owner, twin and meeting only) so the debrief can verify who owns the record; a
conversation without a brief records none, because a brief changes what the twin
may say.
The debrief still reports that no historical brief exists. The context records the
persona's digest, so resuming such a session with an edited persona is refused like
any context change.
The persona holds only who the twin is and how it speaks: `display_name`,
`owner_name`, `role`, `language`, `speaking_style`, `vocabulary`, `ai_disclosure`,
and `allowed_tools`. People in a meeting call the twin by the owner's name, so a
line that opens with `owner_name` ("Rani, can we…", "Hi Rani, …") addresses the
twin just like one naming `display_name` anywhere; a mention elsewhere in the
line ("ask Rani later") does not. What the twin knows about the owner lives in the owner model, so
a persona that still carries `verified_facts` or `goals` is refused with
`persona.knowledge_moved`. `fakeyou owner-model import --persona PATH` moves them
once: each `verified_facts` line becomes a `fact` and each `goals` line a
`preference`, word for word, approved with source `import`; a statement the model
already holds with the same kind is skipped, so running it again adds nothing.
Turn an imported fact that is really a rule into a `decision_rule` with
`owner-model revise`, then delete both keys from the persona file.
`fakeyou brief` drafts from the `room_speakable` items too.
Each session freezes the model version it starts with: the twin answers from
the `room_speakable` items, cites them as `om-<item>`, and a `brief_only`
meeting uses none of them. Forgetting an item does not reach sessions that
already froze it: their records keep what they ran with until the meeting
itself is forgotten with `memory-forget --meeting-id`.

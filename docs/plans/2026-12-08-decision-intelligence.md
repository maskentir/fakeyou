# Decision intelligence v1: a read-only cross-meeting view

**Status: proposed for owner approval.** This note is the design gate for
[#381](https://github.com/maskentir/fakeyou/issues/381). Merging it approves the
first surface and the semantics below; it does not implement them. Implementation
follows in the separate slices at the end, each its own PR.

## What already exists

An audit of `main` at `09afe841` corrected the starting point in #381: the first
cross-meeting synthesis is already shipped, so this design extends it instead of
building a second one.

- `src/fakeyou/debrief/register.py` builds one evidence-backed register across an
  owner's meetings. Every `DecisionRecord` carries its meeting scope, kind, status,
  claim text, assignee and due claims, evidence quotes, and a source fingerprint.
- `src/fakeyou/debrief/decision_digest.py` and `GET /v1/decisions/digest` already
  accept a `since`/`until` window and return records in the window, settled
  supersessions, contradictions, `needs_owner` records, and pending lineage reviews.
- The Decisions web page renders that digest as a fixed "Last 7 days" strip with
  five tallies and at most five flagged relations.
- `Ask your decisions` already answers owner questions over the register with
  embedding retrieval and per-statement record citations. It is on-demand only:
  the owner must already know what to ask.

## The remaining gap

- The web surface is fixed to seven days even though the API accepts a window.
  The digest response itself contains full lists, but the strip renders only five
  flagged relations and presents the rest as counts; needs-owner records are only
  counted, so the strip cannot be used as a triage queue.
- There is no all-time status view. A `needs_owner` record from three months ago,
  or an old unclear record, is invisible on the Decisions landing page unless its
  meeting falls inside the strip's week.
- Neither the digest nor the strip surfaces relation coverage. A missing or
  invalid curated/suggestions sidecar, or a pair the lineage generation window
  never compared, can make relation sections quiet for reasons unrelated to the
  decisions themselves.
- Pending suggestions can be older than any digest window and still need review;
  a windowed view permanently hides that backlog.

## Decision proposed

Add one read-only **Decision intelligence** view, computed on demand from the
existing register, curated lineage, and suggestion sidecars. v1 is deterministic:
it selects, groups, counts, and ages records and stored relations that already
exist. It generates no narrative, calls no model, writes no files, enqueues no job,
and changes no approval or owner-model state. The owner model is deliberately not
an input in v1: it does not label, order, filter, or rank anything in this view.

The view answers four questions for one owner, optionally narrowed to one twin:

1. What needs me? (`needs_owner` records, all time, oldest first)
2. What claims are on the record now, and how old are they? (records partitioned
   by their stored status, with stored replacement links shown as annotations)
3. What changed, conflicts, or awaits review? (stored relations in a chosen
   window, plus the full current pending-review queue)
4. How complete is this picture? (record coverage separately from relation
   coverage; the two are never collapsed into one "complete" verdict)

The other surfaces named in #381 are explicitly not the first slice: a
pre-meeting brief belongs to the chief-of-staff track
([#382](https://github.com/maskentir/fakeyou/issues/382)), and in-meeting answers
already exist as the Ask box and gain no new speaking authority here.

## Rules that do not change

- A meeting statement is never an owner approval. Every record keeps
  `authority: meeting_claim` and `owner_approved: false`; relation views include
  the same fields because both endpoint records are embedded in full.
- A machine suggestion is never an owner decision, and accepting a suggestion
  settles only that the owner reviewed the link. Relationship labels stay the
  stored *potential* labels; nothing in this view upgrades "may replace" or "may
  contradict" into a finding.
- Curated lineage and the suggestions sidecar keep their files, schemas,
  endpoints, and fingerprint rules.
- Debrief JSON stays canonical. No Postgres migration, no new settings key, and no
  persisted snapshot: the view is recomputed per request like the register and
  digest already are.
- Record ids do not change, and every item links back to the existing record page
  with its quotes.

## Semantics

### Status partition

Every record belongs to exactly one record section, by its stored status:

- **Needs owner**: `status == needs_owner`, every kind.
- **Current claims**: `status in {stated, proposed}`, every kind those statuses
  allow: the recorded decision claims, proposals, action items, open questions,
  and owner decisions carrying that status. Items in this section are recorded
  statements and requests, never verified, completed, or resolved ones.
- **Unclear**: `status == uncertain`, every kind. This status deliberately keeps
  disputed, ambiguous, withdrawn, or superseded-in-the-meeting content, so these
  records are never presented as standing.

A record never disappears because of a relation. Direct settled
`potential_supersession` links are annotations on the record -
`may_be_replaced_by_record_ids` and `may_replace_record_ids`, direct links only,
never a transitive closure - so in a chain A -> B -> C all three stay listed and
the owner can see the link that may replace each. "Settled" describes the link's
review state (owner-curated, or a suggestion the owner accepted), not the truth
of the replacement.

### Time and ageing

- `as_of` is the request time from the existing `OwnerRecords.now`. v1 has no
  historical replay: fingerprints and review states are evaluated as stored now,
  because sidecars do not preserve their earlier states. The web copy must say
  the period groups links by the later meeting's date, not by when a link was
  imported or reviewed; a rejection today therefore removes a current conflict
  from every window, by design.
- `since` bounds only Changes and Conflicts. A relation belongs to the window
  when its later record's meeting time is in `[since, as_of)`. Default `since` is
  `as_of - 7 days`, matching today's strip. Pending review, Needs owner, Current
  claims, and Unclear are always evaluated as of `as_of` over all in-scope
  meetings, regardless of `since`.
- The ageing timestamp is `MeetingScope.created_at` - when the session was
  created, exposed as `meeting_created_at`. It is a proxy for meeting time and
  can predate the call for pre-created sessions; the UI labels it "age since the
  meeting was created", never "days overdue", and `due_text` is displayed as the
  recorded claim it is, never parsed into a deadline.
- `age_days = max(0, floor((as_of - meeting_time) / 86400))` using aware
  datetimes. Buckets: `0_7` (0-7 days), `8_30`, `31_90`, `over_90`, and
  `unknown`. A future timestamp yields age 0 and increments a coverage count of
  future meeting times instead of producing a negative age.
- A missing, unparseable, or naive `created_at` gives `age_days: null` and bucket
  `unknown`. The record stays in its status section, sort-last within it; no
  record is ever dropped for lacking an age.

### Relation sections

- **Changes**: settled `potential_supersession` links in the window. Settled
  means owner-curated or owner-accepted suggestion. Pending supersessions are
  not changes; they appear only in Pending review.
- **Conflicts**: current `potential_contradiction` links in the window whose
  review state is curated, accepted, or pending. Rejected suggestions and
  invalidated or unresolved stored links never appear.
- **Pending review**: every current suggestion still `pending`, all time,
  ordered oldest later meeting first, then the earlier record's position, then
  relationship with contradictions first. This is the raw review queue: no pair
  is hidden because a curated link also exists for it, so the queue and the
  record page always agree. Pending links of any relationship, including
  `related_discussion`, appear here while pending; only settled (curated or
  accepted) non-displayable links aggregate under coverage
  `displayed_elsewhere`, while rejected links are tallied as rejected.

Changes and Conflicts project stored links for display. If one ordered pair
carries links from more than one source, each link is returned with its own
source and review state; totals count links, and the response field is named so
(`total_links` semantics are stated in the web copy as "links", not "pairs").
Only the legacy digest keeps its curated-wins collapse, unchanged.

### Ordering and pagination

Record sections group by age bucket in the order `over_90`, `31_90`, `8_30`,
`0_7`, `unknown`; inside a bucket, register position
`(created_at, meeting_id, index)` ascending (oldest first), then record id.
Unknown-age records use the same register position inside their bucket.
Each record section also returns exact per-bucket subtotals.

Relation sections order by their section priority above, then the later record's
register position descending for Changes and Conflicts (newest first) and
ascending for Pending review (oldest first), then the earlier record's position,
then relationship with contradictions first, then the `suggestion_id` or the
ordered record-id pair for curated links. `source` is not a sort key: within a
relation section it is fixed or covered by review state. Section-relative total
phrasing is fixed to what each section shows: Changes counts supersessions,
Conflicts counts contradictions, and Pending review counts pending suggestions.

Each section paginates independently with an opaque cursor in the existing
register style: it encodes the last returned item's full sort key plus query and
result fingerprints, and a stale or mismatched cursor is refused, never guessed.
Query parameters are one shared `limit` (default 20, range 1-100) plus one
optional cursor per section; each section view returns `total`, `items`, and
`next_cursor`. The register page is a cross-check, not the backstop: every item
in every section is reachable through its own cursor.

### Coverage

Coverage is reported in two independent parts and never as one boolean:

- **Records**: in-scope meeting count, counts by the availability the register
  itself returns (a successfully read servable debrief is reported `available`;
  the view does not claim to distinguish `source_expired` after the fact),
  unknown and future meeting times, and deduplicated source limitations.
  `records_complete` requires at least one in-scope meeting and every in-scope
  meeting servable with a parseable, non-future meeting time.
- **Relations**: per in-scope servable meeting, curated and suggestion sidecar
  availability (`available`, `missing`, `invalid`), counts of stored links by
  resolution state (current, invalidated, unresolved), current suggestions by
  review state, whether lineage generation is enabled in the running settings,
  and the generation comparison window (20 meetings, 200 records). Only current
  `potential_supersession` and `potential_contradiction` links are displayable
  (Changes and Conflicts); stored `related_discussion` and
  `no_established_relationship` links count toward coverage totals but aggregate
  under a `displayed_elsewhere: false` banner rather than appearing in any
  section. Its status is the literal `partial` in v1: stored artifacts cannot
  prove that every eligible pair was ever compared, so absence of a link is never
  presented as proof that two records are unrelated. An invalid sidecar
  additionally names its meeting.

An unknown `twin_id` narrows to zero scopes, so `records_complete` is false and
relation status stays `partial`; an empty view never reads as a settled one.

## Shared relation loading

Both builders consume one loader that takes the already owner- and twin-narrowed
scopes, the register, and the record-path resolver, and returns every stored
link with its resolution state before any windowing or display precedence. Twin
narrowing happens at scope selection in the endpoint, before the register or any
sidecar is read, so a cross-twin link can never influence another twin's view.

A stored link is `current` only when all of the following hold, for curated and
suggested links alike: the document is available and matches the later record's
scope; both records exist, are distinct, and come from different meetings of the
same owner and twin; the earlier record's meeting matches the stored earlier
meeting id; both source fingerprints match; and both meeting times parse as
aware datetimes with the earlier strictly before the later. Missing records,
scope mismatches, and cross-twin pairs are `unresolved`; fingerprint or time
order failures are `invalidated`, mirroring `_resolve` and `suggestion_state`.

The loader does not re-check the generation comparison window: that window
constrained which links could be written, and coverage reports it, but a stored
link does not stop being current because newer meetings pushed its earlier side
outside today's window.

This tightens the digest's curated path, which today re-checks only scope and
fingerprints. That is an intentional correctness fix inside DI-1, sequenced as:
first add characterization tests pinning the digest's current behaviour on
well-formed inputs (including stale-fingerprint, ordering, and related-pending
cases the suite lacks today), then move the loader, then add the exclusion tests
for malformed stored links. The digest response shape does not change.

## Domain and API surface

- A pure builder in a new `src/fakeyou/debrief/decision_intelligence.py` takes the
  narrowed scopes, record-path resolver, `since`, `as_of`, lineage-enabled flag,
  `limit`, and per-section cursors, and returns frozen dataclasses. It performs
  file reads only; the API layer calls it through `asyncio.to_thread`, as the
  digest endpoint already does.
- `GET /v1/decisions/intelligence` reuses the `owner_records` dependency. The
  optional `twin_id` uses the existing identifier pattern (`_Identifier` in
  `src/fakeyou/api/decisions.py`) and filters `owner.scopes` before anything is
  built. `since` is an aware datetime; `since >= as_of` fails with the existing
  input error shape and reason `intelligence_window_empty`.
- The response is its own view models. The aged-record view carries every
  `DecisionRecordView` field plus `age_days`, `age_bucket`,
  `may_be_replaced_by_record_ids`, and `may_replace_record_ids` (direct settled
  links only). The relation view carries both embedded records (each with
  `authority: meeting_claim` and `owner_approved: false`), the relationship,
  source, review state (`curated`, `pending`, or `accepted`), `suggestion_id` and
  sidecar revision when suggested, and `imported_at` or `reviewed_at` when stored.
  The top-level view also carries `owner_approved: false`.
- The digest's endpoint and response shape do not change; exclusion tests may
  change its content on malformed stored links by design. OpenAPI artifacts regenerate
  through the existing flow
  (`uv run python -m fakeyou.api.openapi_export`, then `npm run api --workspace web`);
  the shape snapshot test is the breaking-change guard.

## Web surface

- DI-2 replaces the fixed "Last 7 days" strip with the Intelligence section, so
  the page never shows two competing tally sets. The digest endpoint stays for
  API compatibility; the section is its successor in the UI.
- Controls: window presets (7, 30, 90 days) driving only Changes and Conflicts,
  and a twin selector fed by the signed-in account's twins, defaulting to all
  twins. Needs owner, Current claims, Unclear, and Pending review are labelled
  all-time, and a line under the heading states that links are grouped by the
  later meeting's date while review states are as stored today.
- Records render through a thin wrapper that adds the age badge and any
  "may be replaced by" annotation above the existing `DecisionCard`, grouped by
  the bucket subtotals the API returns. Relations render through the digest
  strip's row layout through a shared RelationRow component used by all three
  relation sections; the strip itself is deleted with the replacement.
- Coverage renders before the sections: record incompleteness by count and
  meeting, and the standing relation-coverage note that links only cover
  compared pairs inside the generation window. Pending items link to the later
  record's page, where review already happens.
- The Intelligence section itself issues only `GET` requests. (The Decisions page
  as a whole still contains the Ask box's existing `POST`, which this design does
  not touch.)

## Privacy and authority

- All reads stay inside the authenticated owner's scopes. The builder receives
  scopes only from `owner_records`; no query parameter can widen them.
- The endpoint is `GET`-only. Tests assert the route table gains no write method
  and that a build leaves every record file, sidecar, and owner-model revision
  byte-identical.
- Quotes shown are the same evidence quotes the register already serves to the
  owner. No transcript text beyond those quotes enters the response, and nothing
  is sent to a model or an external service.

## Evidence and tests

Fixtures extend the synthetic meetings already used by the register, lineage,
suggestion, and digest tests; no real meeting content is committed.

- Builder tests pin: the status partition (an uncertain withdrawn proposal never
  renders as current; a stated `decision_claim` does), window boundaries (`since`
  inclusive, `as_of` exclusive), age edges at 7/30/90 days with future and unknown
  meeting times, a three-record supersession chain keeping all three records with
  direct annotations only, needs-owner records surviving supersession,
  contradictions resolving nothing, rejected and stale links excluded, a pending
  suggestion surviving next to a curated link for the same pair, twin narrowing
  before loading, coverage counts including invalid sidecars, and per-section
  cursor walks that reach every item exactly once.
- API tests pin: principal scoping (another owner's records never appear),
  unknown and malformed `twin_id`, empty window and naive datetime refusal,
  `owner_approved` false on the top level and on every embedded record, stale
  cursor refusal, and byte-identical files after a read.
- Web tests pin: preset changes refetch with the right `since`, all-time sections
  ignore the preset, bucket subtotals and truncation/pagination per section,
  coverage warnings, the grouping-date label, and that the section issues no
  mutation requests.
- Existing digest and register suites must pass after the shared relation-loading
  refactor, extended by the characterization tests described above; together they
  are the regression contract. The view models carry per-statement record-id and
  quote citations for every record and relation shown, verified by fixtures with
  synthetic meeting content that pin both present and dropped citations.

## Alternatives considered

- **Only parameterise the existing strip.** Rejected: it fixes the window but
  leaves all-time triage, relation coverage, and the pending queue unserved.
- **An LLM-written synthesis.** Rejected for v1: narrative prose would need its
  own support validation, while every v1 output is a record or stored relation
  that already carries quotes. The Ask box remains the cited free-text surface.
- **Persisted snapshots or a background job.** Rejected for v1: a stored view can
  go stale against sidecar reviews, and the register already accepts
  recompute-per-request cost. Revisit only with measured latency evidence.
- **Topic clustering with embeddings.** Deferred: ranking helpers exist, but
  cluster labels would be new unsupported claims. Deterministic grouping must
  prove useful first.
- **Pre-meeting brief or in-meeting answers as the first surface.** Rejected for
  this issue: the brief belongs to
  [#382](https://github.com/maskentir/fakeyou/issues/382) and can read this view
  later; in-meeting answers already ship as the Ask box and recall.

## Steps (one PR each, after this note is approved)

### DI-1. Domain builder and read endpoint

Characterization tests for the digest, the shared relation loader, the
intelligence builder, `GET /v1/decisions/intelligence`, regenerated OpenAPI
artifacts, and the builder/API tests above. Done when the endpoint answers the
four questions in tests with no model configured at all. This closes criteria 2
and 3 of #381 (cited, unsupported-rejecting synthesis; read-only by construction).

### DI-2. Web intelligence section

Generated client update, the Intelligence section replacing the strip, coverage
warnings, per-section pagination, and web tests, with before/after screenshots in
the PR. Done when the section renders every state (empty, paginated, incomplete
records, partial relations, error) without issuing a write.

### DI-3. Live validation

After DI-2 ships, file a Live session report from the next real meeting the twin
attends: open the intelligence view before and after it, and check the sampled
items against that meeting's journal and debrief. The slice is accepted only when
every sampled item traces to its record and quote; surprises become follow-up
issues, not silent fixes. This closes criterion 4 of #381.

## Approval requested

Merging this note approves: the read-only deterministic first surface replacing
the strip; the status partition and annotation semantics (nothing is ever called
done, resolved, or overdue); pending review as an all-time queue; the two-part
coverage model with relation status `partial` in v1; the
`0_7`/`8_30`/`31_90`/`over_90`/`unknown` age buckets; all-twins as the web
default; and per-section cursors with a 20-item default page. Anything beyond
that - narrative synthesis, notifications, persistence, or speaking from this
view - needs its own issue and decision, and proactive speech additionally waits
for [#383](https://github.com/maskentir/fakeyou/issues/383).

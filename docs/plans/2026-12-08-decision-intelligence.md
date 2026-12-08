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
  There is no twin filter, no older-period view, and no baseline anchored to a
  chosen date.
- There is no all-time triage view. A `needs_owner` record from three months ago
  is invisible unless it falls inside the last seven days; the strip counts such
  records in the window but does not list them.
- Flagged relations stop at five with only a remainder count. There is no full
  pending-review queue and no deterministic ordering contract for what surfaces
  first.
- The digest says nothing about coverage. Meetings whose debrief is missing or
  invalid contribute no records, so a quiet digest can mean "nothing happened" or
  "nothing was servable", and the response does not distinguish them.
- Nothing separates records that a settled supersession has replaced from records
  still standing, so ageing action items, proposals, and open questions cannot be
  reviewed oldest-first.

## Decision proposed

Add one read-only **Decision intelligence** view, computed on demand from the
existing register, curated lineage, and suggestion sidecars. v1 is deterministic:
it selects, groups, counts, and ages records that already exist. It generates no
narrative, calls no model, writes no files, enqueues no job, and changes no
approval or owner-model state.

The view answers four questions for one owner, optionally narrowed to one twin:

1. What needs me? (`needs_owner` records, all time, oldest first)
2. What is still standing? (action items, open questions, proposals, and owner
   decisions that no settled supersession has replaced, grouped by age)
3. What changed or conflicts since a chosen date? (settled supersessions,
   contradictions of any review state, and lineage suggestions awaiting review)
4. How complete is this picture? (meeting coverage and source limitations)

## Rules that do not change

- A meeting statement is never an owner approval. Every record keeps
  `authority: meeting_claim` and `owner_approved: false`; the new response does too.
- A machine suggestion is never an owner decision. Relationships keep their source:
  `owner_curated`, `owner_accepted`, or `machine_suggested`.
- Curated lineage and the suggestions sidecar keep their files, schemas,
  endpoints, and fingerprint rules. A stale fingerprint invalidates a relation
  here exactly as it does in the digest today.
- Debrief JSON stays canonical. No Postgres migration, no new settings key, and no
  persisted snapshot: the view is recomputed per request like the register and
  digest already are.
- Record ids do not change, and every item links back to the existing record page
  with its quotes.

## Semantics

### Time

- `as_of` is the request time from the existing `OwnerRecords.now`. v1 has no
  historical replay: review states and fingerprints are evaluated as stored now,
  because sidecars do not preserve their earlier states.
- `since` bounds only the "changed or conflicts" sections, with the same rule as
  the digest: a relation belongs to the window when its later record's meeting is
  in `[since, as_of)`. Default `since` is `as_of - 7 days`, matching today's strip.
- Age is whole days from the record's meeting time to `as_of`, bucketed
  `0-7`, `8-30`, `31-90`, and `over_90`. Age uses the meeting time, never
  `due_text`: due text is an unparsed claim from the meeting and is displayed as
  recorded, never interpreted as a deadline.
- A meeting whose time cannot be parsed is excluded from aged sections and counted
  in coverage as `unknown_meeting_time`; it is never silently treated as recent.

### Sections

- **Needs owner.** Every record with status `needs_owner`, all time, oldest first.
  A record replaced by a settled supersession stays listed and is annotated with
  the replacing record ids; only the owner can decide it no longer needs them.
- **Still standing.** Records of kind `action_item`, `open_question`, `proposal`,
  or `owner_decision` that are not the earlier side of a settled supersession.
  "Settled" means owner-curated or an accepted suggestion, with current
  fingerprints, reusing the digest's existing rules. The label means only "not
  superseded by a settled relation": Fakeyou has no completion lifecycle, so the
  view never calls a record done, overdue, or resolved. Sorted oldest first.
- **Changes.** Settled `potential_supersession` relations with the later meeting
  in the window, newest first.
- **Conflicts.** `potential_contradiction` relations with the later meeting in the
  window, any review state, newest first. A contradiction resolves nothing: both
  records can also appear under Still standing.
- **Pending review.** Current machine suggestions still `pending`, with the later
  meeting in the window. Contradictions sort before supersessions, then newest
  first. Rejected and stale suggestions never appear.
- **Coverage.** Per in-scope meeting: total count, count by debrief availability,
  unknown meeting times, and the deduplicated `source_limitations` of servable
  reports. `complete` is true only when every in-scope meeting is servable and
  has a parseable meeting time.

Ordering inside every section is total and deterministic: the sort above, then
the register position `(meeting_created_at, meeting_id, index)`, then record id.

### Bounds

Each section returns `total`, at most `limit` items (query parameter, default 20,
range 1-100), and `truncated`. Totals are exact for the computed register;
truncation never changes ordering. There is no cursor in v1: raising `limit` is
the only way to see more, and the register page remains the exhaustive browser.

## Domain and API surface

- A pure builder in a new `src/fakeyou/debrief/decision_intelligence.py` takes the
  owner's scopes, record-path resolver, `since`, `as_of`, optional `twin_id`, and
  `limit`, and returns frozen dataclasses. It performs file reads only; the API
  layer calls it through `asyncio.to_thread`, as the digest endpoint already does.
- Relation loading is shared with the digest instead of copied: the fingerprint,
  curation, suggestion-state, and curated-over-suggested precedence rules move
  behind one helper that both builders consume, with the digest's current outputs
  pinned by its existing tests before the move.
- `GET /v1/decisions/intelligence` takes optional `since` (aware datetime),
  `twin_id`, and `limit`. It reuses the `owner_records` dependency, so scopes are
  derived from the authenticated principal and a `twin_id` can only narrow them.
  An unknown `twin_id` yields an empty, complete view rather than another owner's
  data or an existence signal, matching the register query behaviour.
- `since >= as_of` fails with the existing input error shape and reason
  `intelligence_window_empty`. Naive datetimes are refused by the same aware
  datetime parsing the digest uses.
- The response is its own view models (`DecisionIntelligenceView`, section views,
  and an aged-record view adding `age_days`, `age_bucket`, and
  `superseded_by_record_ids` to the existing record view fields). The digest
  endpoint and its response do not change.
- OpenAPI artifacts regenerate through the existing flow
  (`uv run python -m fakeyou.api.openapi_export`, then `npm run api --workspace web`);
  the shape snapshot test is the breaking-change guard.

## Web surface

- The Decisions page gains an **Intelligence** section below Ask and above the
  existing strip: window presets (7, 30, 90 days) that drive only the Changes
  and Conflicts sections, plus a twin selector fed by the signed-in account's
  twins, defaulting to all twins.
- Each section shows its exact total, its first page of record or relation cards
  reusing `DecisionCard` and the digest relation row, and a truncation note when
  more exist. Needs-owner and Still standing are labelled all-time so the window
  presets cannot be misread as filtering them.
- Coverage renders before the sections: an incomplete picture says how many
  meetings are missing or invalid instead of letting quiet read as settled.
- Relationship labels reuse the existing wording ("May contradict",
  "May replace"). Machine-suggested relations are badged as suggestions, never as
  findings, and pending items link to the later record's page where review already
  happens. No control on this page writes anything.

## Privacy and authority

- All reads stay inside the authenticated owner's scopes. The builder receives
  scopes only from `owner_records`; no query parameter can widen them.
- The endpoint is `GET`-only and the page issues no mutations. Tests assert the
  route table gains no write method and that a build leaves every record file,
  sidecar, and owner-model revision byte-identical.
- Quotes shown are the same evidence quotes the register already serves to the
  owner. No transcript text beyond those quotes enters the response, and nothing
  is sent to a model or an external service.

## Evidence and tests

Fixtures extend the synthetic meetings already used by the register, lineage,
suggestion, and digest tests; no real meeting content is committed.

- Builder tests pin: window boundaries (`since` inclusive, `as_of` exclusive),
  age bucket edges at 7/30/90 days, unknown meeting times, needs-owner records
  surviving supersession with their annotation, a three-record supersession chain
  leaving only the last record standing, contradictions resolving nothing,
  rejected and stale suggestions excluded, curated-over-suggested precedence,
  twin narrowing, coverage completeness, and section totals under truncation.
- API tests pin: principal scoping (another owner's records never appear),
  unknown twin, empty window refusal, naive datetime refusal, `owner_approved`
  false on every record, and byte-identical files after a read.
- Web tests pin: preset changes refetch with the right `since`, all-time sections
  ignore the preset, coverage warning rendering, truncation notes, and that the
  section issues no mutation requests.
- Existing digest and register suites must pass unchanged after the shared
  relation-loading refactor; their assertions are the regression contract.

## Alternatives considered

- **Only parameterise the existing strip.** Rejected: it fixes the window but
  leaves all-time triage, coverage, and the review queue unserved.
- **An LLM-written synthesis.** Rejected for v1: narrative prose would need its
  own support validation, while every v1 output is a record or relation that
  already carries quotes. The Ask box remains the cited free-text surface.
- **Persisted snapshots or a background job.** Rejected for v1: a stored digest
  can go stale against sidecar reviews, and the register already accepts
  recompute-per-request cost. Revisit only with measured latency evidence.
- **Topic clustering with embeddings.** Deferred: ranking helpers exist, but
  cluster labels would be new unsupported claims. Deterministic grouping must
  prove useful first.

## Steps (one PR each, after this note is approved)

### DI-1. Domain builder and read endpoint

Shared relation loading, the intelligence builder, `GET /v1/decisions/intelligence`,
regenerated OpenAPI artifacts, and the builder/API tests above. Done when the
endpoint answers the four questions in tests with no model configured at all.

### DI-2. Web intelligence section

Generated client update, the Intelligence section with presets and twin selector,
coverage warning, and web tests, with before/after screenshots in the PR. Done
when the section renders every state (empty, truncated, incomplete coverage,
error) without issuing a write.

### DI-3. Live validation

After DI-2 ships, file a Live session report from the next real meeting the twin
attends: open the intelligence view before and after it, and check the sampled
items against that meeting's journal and debrief. The slice is accepted only when
every sampled item traces to its record and quote; surprises become follow-up
issues, not silent fixes.

## Approval requested

Merging this note approves: the read-only deterministic first surface, the
section semantics (including "still standing" never meaning done), the
`0-7`/`8-30`/`31-90`/`over_90` age buckets, all-twins as the web default, and the
20-item default section limit. Anything beyond that — narrative synthesis,
notifications, persistence, or speaking from this view — needs its own issue and
decision, and proactive speech additionally waits for
[#383](https://github.com/maskentir/fakeyou/issues/383).

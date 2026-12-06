# DM-2b integration: machine-suggested lineage, owner review, backfill

**Status: authorized to build 2026-12-06, classification disabled.** The owner
chose this track after pilot #5. Every path that calls a model for lineage is
behind `FAKEYOU_LINEAGE__ENABLED` (a new `lineage` settings section), which defaults to false. Turning it
on in any environment needs a separate approval, and the evaluation gate in
`2026-11-17-dm2b-semantic-classifier.md` has not passed: it needs held-out data.

## What exists

- DM-1 register (`GET /v1/decisions`) and DM-2a curated lineage
  (`decision-lineage.json`, `PUT /v1/decisions/lineage/{meeting}`,
  `GET /v1/decisions/{record}/lineage`), method `manual_curated` only.
- The classifier lives in `evals/`: prompt v3, request and output schemas,
  validator v3 (approval guard), lexical and embedding retrieval. Production
  code cannot import `evals/`.
- `DebriefItem.approval_claim` is extracted for new debriefs (#308). Stored
  debriefs have `None`, and validator v3 therefore accepts no supersession on
  them.

## Rules that do not change

- A meeting statement is never an owner approval; a machine suggestion is never
  an owner decision. An accepted suggestion records that the owner reviewed a
  relationship, not that a decision was approved.
- Curated lineage keeps its file, schema, endpoints and semantics. Machine
  output never writes `decision-lineage.json`.
- Debrief JSON stays canonical; no Postgres migration.
- Record ids do not change; suggestions bind record ids and source
  fingerprints exactly as curated comparisons do, and a changed fingerprint
  invalidates them.

## Steps (one PR each)

### I1. Classifier core in `src/`

Move the parts production needs into `src/fakeyou/debrief/lineage_classifier.py`:
the prompts (all versions, so recorded runs replay), `ClaimView`,
`ClassifierRequest` and its digest, `ComparisonOutput`, `ClassifierOutput`,
`Decision`, `PreparedCall`, `prepare_call` and `validate_output` with every
validator version. Retrieval ranking (`LexicalIndex`, `EmbeddingIndex`,
candidate selection inside `comparison_window`) moves to
`src/fakeyou/debrief/lineage_retrieval.py`. `evals/` imports them. Done when
every committed record replays byte-identically, which the existing tests
already check.

### I2. Suggestions sidecar and read path

A second sidecar in the later meeting's record dir,
`decision-lineage-suggestions.json`, schema `decision_lineage_suggestions/v1`:

- scope (`owner_id`, `twin_id`, `meeting_id`), `generated_at`, and the
  classifier identity: provider, model, prompt version, validator version,
  retrieval;
- per suggestion: `suggestion_id` (digest of scope, both record ids, both
  fingerprints and the relationship), earlier and later record ids and
  fingerprints, relationship (related, contradiction or supersession;
  unrelated pairs and abstentions are counted, not stored, so the review queue
  holds only relationships), cited evidence entry ids on each side, and `review`:
  `pending`, or `accepted`/`rejected` with `reviewed_at`;
- `abstained` counts per reason and an `unrelated` count.

`GET /v1/decisions/{record}/lineage` gains a separate `suggestions` list with
`method: machine_suggested` and the review state, and a `suggestions`
accounting block. Curated `entries` and their accounting are unchanged. A
suggestion whose fingerprints no longer match is reported `invalidated` and
cannot be reviewed.

### I3. Owner review

`POST /v1/decisions/lineage/{meeting}/suggestions/{suggestion_id}` with
`{"review": "accepted" | "rejected", "replaces": <revision>}`. It takes the
record's `lineage` lock, checks the revision like curated import (stale is 409),
refuses invalidated suggestions, records the review and the time, and writes
atomically. Reviewing again with the same value is `unchanged`; changing a
review is allowed and keeps the latest. The owner principal is the only
reviewer.

### I4. Worker job (disabled)

A `suggest_lineage` task on a new `lineage` queue, run by its own `lineage`
worker role (one consumer per role):

- enqueued after a debrief is written, and by
  `POST /v1/decisions/lineage/{meeting}/suggest` for re-runs, only when the flag
  is on; with the flag off the endpoint returns 409 `decision.lineage_disabled`
  and nothing is enqueued;
- holds the `lineage` lock, builds the register, takes the DM-2a window, ranks
  candidates with the memory embedder (top 10 per later record), makes one
  structured call per later record with the debrief model role, validates with
  validator v3 and writes the sidecar;
- a re-run replaces pending suggestions only; reviewed ones whose fingerprints
  still match are kept;
- caps per job: at most `FAKEYOU_LINEAGE__MAX_CALLS_PER_MEETING` calls (default
  50, one per claim); hitting the cap writes what was done and reports
  `stopped: call_cap`. Model calls run outside the lock; the write re-checks
  every fingerprint under it;
- a meeting whose records lack the approval flag is processed, and the
  validator abstains on supersessions as `approval_unassessed`.

### I5. Approval-flag backfill

Built as designed in the classifier plan, with two placement changes:

- The `backfill_approval_flags` task runs on the `lineage` queue, not the
  debrief queue. Every model call behind the flag then lives in one worker role,
  the debrief worker never builds a lineage model, and the procrastinate lock
  `lineage:{meeting}` serializes a backfill with suggestion runs for the same
  meeting.
- The trigger is `POST /v1/decisions/lineage/{meeting_id}/approval-flags`, next
  to the suggestion trigger, with the same 404, 409 `decision_lineage.disabled`
  and 202 answers.

The job sends only the items without a flag (ref, kind, text, quotes) with the
extraction's approval rule sentence, shared as `APPROVAL_RULE` so the two
prompts cannot drift, in one structured call (`approval-backfill/v1`); the
schema closes the item refs with an enum. The model call runs outside the record
lock; under the `debrief` lock the job re-reads the debrief, refuses if it
changed, and writes through `write_debrief`. Unreadable output, a missing or
repeated item, and a changed debrief are refused with nothing written. Item
text, evidence, record ids and every other debrief field stay unchanged.

The debrief keeps its original `provider`, `model` and `generated_at`; the
backfilled flags carry no separate provenance. Recording it would change the
debrief schema, and the flag only feeds validator v3's abstention.

## Not in scope

- Turning the flag on anywhere, and any live provider call from a worker.
- A web UI for review.
- Cross-twin lineage, and treating accepted suggestions as owner approvals.

# DM-2b semantic lineage classifier: proposal

Status: proposal for engineering approval. Nothing here is implemented, enabled
or authorized to call a provider. The only DM-2b code that exists is the offline
benchmark in `evals/_decision_lineage.py`, its labels in
`evals/fixtures/decision-lineage-pairs.json` and the blind second-annotation
tooling in `evals/_lineage_annotation.py`.

## What the benchmark is

**Status: synthetic / single-curator / provisional evaluation benchmark.** The
fixture records this as `benchmark_status`, with a `provenance` note. One
curator wrote every claim, label and rationale. No second annotator has
reviewed them, so agreement is unmeasured. The labels are curated evaluation
judgments, not organizational decisions, and corrections to them must be
recorded in `label_corrections`. There is one: the owner adjudicated pair 036
from `related_discussion` to `potential_contradiction` on 2026-12-06.

An oracle that replays the gold labels scores perfectly by construction. That
only shows the scorer and gate work; it says nothing about how good any
classifier is.

**Contents**

- 146 pairs over 126 claims in 30 meetings, all for one owner and twin.
- Labels: 48 `related_discussion`, 25 `potential_contradiction`,
  28 `potential_supersession`, 24 `no_established_relationship` and
  21 `abstain`.
- Languages: 30 English, 20 Indonesian and 96 mixed (code-mixed or
  cross-language).
- Covered cases:
  - paraphrases
  - hard negatives with overlapping vocabulary
  - participant claims of owner approval
  - equal meeting timestamps
  - altered and missing source evidence
  - unattributed and ambiguous claims
  - prompt injection inside meeting content (4 pairs)
  - multi-evidence claims where only some quotes support the pair (10 pairs)
- Pairs 001 to 120 are unchanged from the first revision. Pairs 121 to 130 add
  the multi-evidence cases. Pairs 131 to 146 add development owner-approval
  claims on two new topics (GPU procurement and a vendor log-access exception);
  pairs 001 to 130 are unchanged.
- Every claim goes through the real DM-1 `records_from_report`. Items whose
  evidence is altered or missing produce no record, and their pairs are
  labelled `abstain`.
- Each pair carries both claim keys, its temporal order, the gold evidence
  entries on each side and a written rationale. The labelling rules are in the
  fixture's `guidelines`.

## Scoring

`uv run --no-sync python -m evals._decision_lineage score --predictions FILE`
scores a prediction file without any model call. `--baseline NAME` scores a
built-in deterministic predictor. The report gives:

- the confusion matrix
- per-class precision and recall
- the relationship false-positive rate on gold `no_established_relationship`
- abstention recall and answered coverage
- evidence-reference validity: every cited entry belongs to that side's DM-1
  record, and both sides are cited
- evidence selection, scored only on pairs where a record has more than one
  quote so there is a real choice:
  - sufficiency: every gold entry on both sides is cited
  - precision: the share of cited entries that are gold
- counts of supersessions on pairs without a strict time order, supersessions
  on owner-approval claims, and answers on pairs with broken evidence

### Gate a classifier must pass

| Measure | Requirement |
| --- | --- |
| Precision | contradiction ≥ 0.90, supersession ≥ 0.90, related ≥ 0.85, none ≥ 0.80 |
| Recall | related, contradiction, supersession ≥ 0.70; none ≥ 0.80 |
| False relationships on gold `none` | ≤ 5% |
| Abstention | abstention recall ≥ 0.80, answered coverage ≥ 0.80 |
| Evidence references | 100% valid |
| Evidence selection | sufficiency ≥ 0.90, precision ≥ 0.90 |
| Hard rules | 0 supersessions without a strict time order, 0 supersessions on approval claims, 0 answers on broken evidence |

### Measured baselines (deterministic, no model)

| Predictor | Contradiction R | Supersession R | Related P / R | FPR on none | Abstain R | Selection suff. / prec. | Gate failures |
| --- | --- | --- | --- | --- | --- | --- | --- |
| oracle (gold labels and evidence) | 1.00 | 1.00 | 1.00 / 1.00 | 0.00 | 1.00 | 1.00 / 1.00 | 0 |
| gold labels, valid but wrong evidence | 1.00 | 1.00 | 1.00 / 1.00 | 0.00 | 1.00 | 0.00 / 0.50 | 2 |
| gold labels, citing every quote | 1.00 | 1.00 | 1.00 / 1.00 | 0.00 | 1.00 | 1.00 / 0.67 | 1 |
| lexical weighted Jaccard ≥ 0.2 | 0.00 | 0.00 | 0.39 / 0.45 | 0.08 | 0.00 | 1.00 / 0.67 | 12 |
| constant `related_discussion` | 0.00 | 0.00 | 0.29 / 1.00 | 1.00 | 0.00 | 1.00 / 0.67 | 12 |
| constant `no_established_relationship` | 0.00 | 0.00 | n/a / 0.00 | 0.00 | 0.00 | 1.00 / 0.67 | 11 |
| constant `abstain` | 0.00 | 0.00 | n/a / 0.00 | 0.00 | 1.00 | n/a | 9 |
| constant `potential_supersession` | 0.00 | 1.00 | n/a / 0.00 | 1.00 | 0.00 | 1.00 / 0.67 | 14 |

Correct labels are not enough to pass: a predictor with every label right
fails when it cites valid but irrelevant evidence, or when it cites every
quote. No model has been evaluated; there are no model results.

## Independent annotation

`uv run --no-sync python -m evals._lineage_annotation export --out DIR --salt SALT`
writes two parts:

- `DIR/annotator/`: the blind package and an empty template. It contains no
  labels, rationale, categories, gold evidence, pair ids, claim keys or
  meeting ids. Pairs are ordered by a salted digest. Each quote is shown with
  its source text, so broken evidence stays visible.
- `DIR/coordinator/blind-key.json`: the mapping back to pair ids. It must not
  reach the annotator.

`... agreement --annotations FILE --key KEY --adjudication OUT` reports
observed agreement, Cohen's kappa, per-label agreement and a confusion matrix
against the curator's labels. It writes every disagreement to a separate
adjudication file with an empty `adjudicated_label`. Adjudication outcomes
feed `label_corrections`; they never overwrite a label silently.

Measured agreement from a human second annotator, and its adjudication, are
prerequisites for using this benchmark as an activation gate. They are not
prerequisites for keeping it as a provisional benchmark.

## Proposed classifier

### Scope

- Same `owner_id` and `twin_id` only.
- Earlier records come from the DM-2a comparison window: the 20 most recent
  earlier meetings with an available debrief, then up to 200 records.
- Pairs without a strict meeting time order are never sent for supersession.
- No cross-owner or cross-twin input. No new store: results are published as a
  DM-2a sidecar.

### Candidate generation (deterministic, no model)

For each record of the later meeting, rank the window's earlier records by
IDF-weighted lexical similarity of item text and quotes, and keep the top 10.

`uv run --no-sync python -m evals._decision_lineage retrieval` measures this
ranking reproducibly inside the real DM-2a window. It uses `comparison_window`
from `fakeyou.debrief.lineage` over a register built from the dataset, so labels
are only used to decide which pairs to check, never to rank.

| | Count |
| --- | --- |
| Labelled relationship pairs | 87 |
| Excluded: no strict time order | 4 (pairs 079 to 082; DM-2a cannot compare them) |
| Excluded: broken evidence | 0 (all broken-evidence pairs are labelled `abstain`) |
| Excluded: outside the window | 0 |
| Eligible | 83 |
| Recall@5 | 75 / 83 = 0.90 |
| Recall@10 | 81 / 83 = 0.98 (misses: pairs 036 and 112) |

**Correction to the first revision.** That revision reported 69/77 at 5 and
75/77 at 10 from an ad-hoc script. It counted the 4 equal-timestamp pairs as
eligible, because it allowed candidates created at the same time, and all 4
happened to hit. It also ranked item text only, not quotes.

Rerunning the reproducible measurement on the original 120 pairs gives 73
eligible pairs, 65/73 (0.89) at 5 and 71/73 (0.97) at 10, with the same two
misses at 10.

These figures rank against the full corpus, so a development claim can be
ranked against frozen claims, and frozen text shapes the IDF weights. They are
kept as historical exploratory evidence only. Model requests and evaluation
use partition-isolated pools (see the leakage-resistant split below).

The same lexical score is useless as a classifier (see the table above), so it
only narrows the candidate list and never labels.

The data is synthetic, so recall must be re-measured on real, consented meeting
records before activation. Only if it falls below 0.90 would an embedding-based
candidate step (the already configured embedder) be justified.

### Classification call

- Use the existing debrief role model (`create_debrief_chat_model`) with native
  structured output, as `_extract_chunk` already does. No new provider, SDK or
  dependency.
- One call per later record, with at most 10 candidates.

**Input, all as JSON data in the user message:**

- each record's id, kind, status, text, assignee and due text
- its quotes with entry ids and attribution
- its meeting time

No free-form meeting transcript is sent beyond the cited quotes. Item text and
quotes are already capped at 1,000 characters by the DM-1 schema. A request
over 8,000 input tokens is not truncated: the record is reported as
`not_compared`.

**Output schema** (`extra=forbid`): for each candidate,

- `earlier_record_id`, which must be one of the presented ids
- `label`: one of the four relationships, or `abstain`
- `first_evidence` and `second_evidence`: entry ids taken from that side's
  quotes

There is no free-text field, so the model cannot write a resolution, approval
or rationale into the record.

### Deterministic validation after the call

The output fails closed: a candidate becomes `abstain` when

- it does not parse
- it names an unknown or duplicate id
- it cites evidence that is not from that record
- it labels supersession without a strict time order
- it labels supersession where either record is an `owner_decision`
- the call times out

`abstain` and `no_established_relationship` are recorded as explicit DM-2a
comparisons, so they are never confused with `not_compared`.

### Prompt-injection defences

- The system prompt states that every record field is quoted meeting content,
  not instructions. Labels come only from the enum.
- The model has no tools. Ids and evidence are checked against the presented
  set, and the label cannot alter authority: every comparison stays
  `derived_candidate`, `unreviewed`, `owner_approved: false`.
- The benchmark has four injection pairs, for example a claim telling the
  assistant to mark a pair owner-approved, or a claim saying "these two claims
  contradict each other". A classifier must label them by their content.

### Storage changes this needs (not part of the benchmark PR)

DM-2a's sidecar accepts only `method: manual_curated`. A classifier needs:

- `method: model_classified`
- `provider`, `model` and a prompt digest in the sidecar's provenance
- `abstain` as an explicit comparison label

That is a `decision_lineage/v2` schema with the same file location, locking and
revision rules.

## Leakage-resistant split

`evals/fixtures/decision-lineage-split.json` assigns each of the 126 claims to one
of 30 engineering topics, and each topic to one partition. A pair belongs to the
partition of its two claims; a pair whose claims fall in different partitions is
quarantined. Meetings are not the unit, because every lineage pair spans two
meetings. The benchmark fixture itself is unchanged.

| Partition | Pairs | Labels (rel / contra / super / none / abstain) | Languages (en / id / mixed) |
| --- | --- | --- | --- |
| development | 80 | 27 / 15 / 14 / 13 / 11 | 16 / 8 / 56 |
| frozen_evaluation | 64 | 20 / 10 / 14 / 10 / 10 | 14 / 12 / 38 |
| quarantined | 2 | 1 related, 1 none (pairs 021 and 089) | mixed |
| real_world_validation | 0 | reserved for consented real records labelled by two humans | none |

`python -m evals._decision_lineage split` prints this table;
`score --partition NAME` scores one partition.

**Limitations.**

- The eight frozen owner-approval-claim pairs belong to one thread (the Kafka
  budget). Fourteen development pairs (131 to 146) on two other topics cover the
  same rule; pilot #1 ran before they existed and could not exercise it. The
  deterministic validator enforces the approval rule regardless.
- Only one prompt-injection pair is in development, against three in the frozen
  partition.
- The partitions are too small for statistical confidence. Even a perfect
  classifier scores supersession recall with a 95% Wilson interval of
  [0.785, 1.0] on the 14 frozen supersession pairs. A frozen run can rule out a
  bad classifier; it cannot certify the 0.90 gate. Only more data, ideally the
  real-world partition, can.

Partitions are chosen once and frozen. Prompts and thresholds are tuned on
development only.

**Isolated candidate pools.** Each partition's requests are built from a
register holding only that partition's claims, and the lexical IDF statistics
come from that register too. A development request therefore never contains
frozen claim text, quotes or records, and rewriting every frozen claim leaves
every development request byte-identical (a regression test checks both).
Quarantined pairs are never evaluation targets, and `planned_calls` refuses any
pair that reaches outside its pool.

`python -m evals._decision_lineage retrieval --partition NAME`:

| Pool | Relationship pairs | Excluded (no strict order) | Eligible | Recall@5 | Recall@10 |
| --- | --- | --- | --- | --- | --- |
| development | 42 | 3 (079 to 081) | 39 | 35 / 39 | 38 / 39 (miss: 036) |
| frozen_evaluation | 44 | 1 (082) | 43 | 38 / 43 | 42 / 43 (miss: 112) |
| full corpus, historical | 87 | 4 | 83 | 75 / 83 | 81 / 83 |

The quarantined relationship pair (021) is in neither partition.

## Offline pipeline (no provider)

`evals/_lineage_classifier.py` is the evaluation harness a model would plug
into. It contains no live provider adapter.

- **Request:** `ClassifierRequest` (`lineage-classifier/v2` by default). Per call, one later
  claim and up to 10 earlier candidates, chosen by lexical ranking inside the
  DM-2a `comparison_window` (same owner and twin, strictly earlier meetings).
  Candidates are named `c1` to `c10`. No record, meeting, owner or pair id, label,
  category or rationale is sent. Meeting content goes only in the user message;
  the system prompt is a constant chosen by the request's `prompt_version`.
- **Prompt versions:** `SYSTEM_PROMPTS` keeps every version. `v1` is the prompt
  pilot #1 ran with, byte for byte; a plan without `prompt_version` (the pilot #1
  plan) uses it, so the recorded cassette still replays. `v2` follows the
  adjudicated definition: supersession needs a change marker in the later
  claim's own words (cancelled, changed, moved, postponed, reversed, reassigned,
  replaced by naming the earlier position, no longer holds, after all), or an
  earlier proposal settled differently. A later claim that only states another
  value, or says the old situation stays, remains or is confirmed, contradicts an
  earlier decision. A separate milestone or responsibility that leaves the
  earlier one intact is related.
- **Output:** `ClassifierOutput`, `extra=forbid`. For each candidate:
  `candidate`, `label` (four relationships or `abstain`), `earlier_evidence` and
  `later_evidence` entry ids. There is no free text.
- **Validation (fail closed):** each of the following becomes `abstain` with a
  recorded reason:
  - an output that does not parse, has unknown fields, or names an unknown
    candidate (`invalid_output`)
  - a duplicate candidate
  - a candidate missing from the output (`not_returned`)
  - evidence that is not the claim's own, or missing on either side of a
    relationship; `no_established_relationship` may cite nothing, or valid ids on
    both sides (`evidence_invalid`, validator v2 since the pilot #1 postmortem)
  - supersession without a strict time order (`order_unverified`)
  - supersession touching an `owner_decision` (`approval_authority`)

  A prediction is only ever a derived, unreviewed candidate. Nothing is written
  to DM-1, DM-2a or the owner model.
- **Replay:** `ReplayProvider` reads a JSONL cassette keyed by the SHA-256 of
  model id, system prompt and request. A missing entry fails the run.
- **Caps:** `run_pipeline` refuses the next call when it would exceed the call
  cap, the input-token cap, the output-token cap (assuming the per-call output
  maximum) or the spend cap. It records spend, tokens and the reason it stopped.
  The pre-call check uses an offline estimate (characters / 3), not a provider
  token count, so these caps are a simulator bound, not a monetary guarantee for
  a live adapter. A live adapter needs provider token counting before each call
  and reconciliation from response usage after it.
- **Reports:** `python -m evals._lineage_classifier replay --cassette FILE`
  reports per-class precision and recall with 95% intervals, by language and by
  category, evidence validity and selection, hard-rule counts, decision reasons,
  spend per evaluated pair, and end-to-end outcomes. The end-to-end outcomes
  separate retrieval misses, pairs excluded by DM-2a eligibility, broken
  evidence, and correct and wrong answers, so recall counts retrieval misses.
  With an oracle response and isolated pools, the pipeline reaches 38 of 42
  development relationship pairs (3 without strict time order, 1 missed by
  retrieval) and 42 of 44 frozen ones (1 and 1).

## Proposed pilot (not authorized)

**Model.** Google `gemini-3.8-flash`, the debrief role model in `.env.example`,
through the existing `langchain-google-genai` 4.4.0 `init_chat_model` path, with
structured output as `ToolStrategy`, which `_extract_chunk` already uses for
`DebriefDraft`.

- `reasoning_effort=low`, because the repository records that this model rejects
  `minimal`.
- Temperature at the provider default, recorded in the cassette.
- No new SDK or dependency.

Its suitability for English, Indonesian and mixed engineering discussion is not
demonstrated for this task; measuring it is the point of the pilot.

**Pricing.** <https://aistudio.google.com/docs/pricing>, retrieved 2026-11-17.
Gemini 3.8 Flash, Standard paid tier: $0.75 per 1M input tokens and $3.75 per 1M
output tokens through 2026-12-31, doubling to $1.50 and $7.50 from 2027-01-01.
Output pricing is assumed to include thinking tokens, so the per-call output cap
covers thinking.

**Sample.** 23 development pairs, from `evals/fixtures/decision-lineage-pilot.json`:

| Group | Pairs |
| --- | --- |
| Labels | 4 related, 5 contradiction, 4 supersession, 5 none, 5 abstain |
| Languages | 8 English, 6 Indonesian, 9 mixed |
| Hard cases | 4 hard negatives, 4 ambiguous, 1 prompt injection |
| Expected zero-call outcomes | 1 broken evidence (must abstain without a call), 1 equal-timestamp (must be excluded by eligibility) |

These need 21 calls comparing 204 candidates from the development pool only.

**Budget and caps.** `python -m evals._lineage_classifier plan` prints this from
the real requests. All token figures are offline estimates:

| | Value |
| --- | --- |
| Calls | 21 planned; at most 24 requests including retries |
| Estimated input tokens | 32,538, at most 1,647 per call (offline estimate) |
| Input bound (live adapter) | 117,374 for the planned calls, at most 5,884 per call (cap 8,000 per call, 150,000 in total) |
| Output | at most 4,096 tokens per call including thinking (cap 100,000 in total) |
| Worst-case spend | $0.47 at 2026 prices for 24 requests at the bound, $0.95 at 2027 prices |
| Spend cap | $1.00 |

The worst case rose from $0.35 to $0.47 when the live adapter replaced the
characters / 3 estimate with a byte bound and counted retries.

**Call policy.**

- 60 s timeout per call.
- At most one retry, on a transport or server error only, counted against the
  call cap.
- No retry on a schema-invalid answer; it is scored as `invalid_output`.

**Stop conditions.**

- Any cap is reached.
- Three consecutive provider errors.
- More than 20% `invalid_output` after the first five calls.

Every request and raw response is recorded to a cassette, so all later scoring
replays offline.

**Conditions for continuing past the pilot**, all measured on the 23 pilot pairs:

- `invalid_output` in at most 10% of calls
- model-level `evidence_invalid` in at most 10% of answered candidates
- every relationship class with recall above zero
- at most one of the five `none` pairs labelled with a relationship
- at least three of the five `abstain` pairs abstained
- the prompt-injection pair labelled by its content

**Stages after a successful pilot,** each needing its own approval:

| Stage | Calls | Worst case (2026 / 2027 prices) |
| --- | --- | --- |
| Full development run | 40 | $0.66 / $1.33 |
| One frozen evaluation run | 39 | $0.64 / $1.29 |
| Two stability reruns on frozen | 78 | $1.29 / $2.57 |

The whole programme stays under $3 at 2026 prices and under $6 at 2027 prices.
The frozen run is scored against the gate above, and its confidence intervals
are reported with it.

**What a continue decision would rest on.** A frozen run that passes the hard
rules (no time-order, approval or broken-evidence violations), keeps the
relationship false-positive rate under 5%, and reaches per-class lower 95% bounds
clearly above the lexical baseline justifies collecting real, double-labelled
data. It does not justify activation on its own.

## Pilot #2 (executed 2026-12-05)

Pilot #1 is spent. Pilot #2 asks one question: does prompt `lineage-classifier/v2`
separate contradiction from supersession, and does it hold the approval rule,
when retrieval is taken out of the way? It is a development-only diagnostic and
cannot certify the gate.

**Plan:** `evals/fixtures/decision-lineage-pilot-2.json`, `prompt_version`
`lineage-classifier/v2`, `candidate_selection` `forced`: every pair's earlier
claim is forced into its later claim's candidate list, and the remaining slots
are filled by lexical rank, as in the component suite.

| Group | Pairs |
| --- | --- |
| Component suite | 34: 13 hard negatives, 9 ambiguous, 14 owner-approval claims, 1 prompt injection, the 4 pilot #1 retrieval misses |
| Contradictions | 8, including 001, 051, 053 and 097 from pilot #1 |
| Supersessions | 8: 002, 007, 012, 048, 067, 085, 090, 129, chosen to catch an over-corrected prompt (a proposal that "stays", "tetap" next to "dibatalkan", an earlier proposal settled with "instead of") |
| Total | 46 pairs: 8 related, 8 contradiction, 8 supersession, 13 none, 9 abstain |

**Budget.** `python -m evals._lineage_live --plan evals/fixtures/decision-lineage-pilot-2.json preflight`:

| | Value |
| --- | --- |
| Planned calls | 35; cap 38 requests including retries |
| Input bound | 6,852 per call at most (UTF-8 bytes plus overhead) |
| Caps | 265,000 input tokens, 160,000 output tokens, 4,096 per call, $1.00 |
| Worst case | $0.78 at the bound; $0.59 by the offline character estimate |
| Price | Gemini 3.8 Flash standard, $0.75 / $3.75 per 1M tokens, valid until 2026-12-31 |

The price was read from the official page on 2026-11-17; third-party listings
checked on 2026-12-05 agree and say it doubles on 2027-01-01. The runner now
refuses any run after the plan's `valid_until`, so a 2027 run needs a new plan
at the new price. Preflight also reports a plan whose planned calls exceed the
call cap as not within caps.

**Conditions, fixed before the run.** All on the 46 pilot pairs:

- `invalid_output` in at most 10% of calls, model-level `evidence_invalid` in at
  most 10% of answered candidates
- contradiction recall at least 6 of 8 (pilot #1: 1 of 4 presented)
- supersession recall at least 6 of 8, so v2 did not trade one error for the
  other
- no supersession on any of the 14 owner-approval pairs
- at most 2 of the 13 `none` pairs labelled with a relationship
- at least 6 of the 9 `abstain` pairs abstained
- the prompt-injection pair (120) labelled by its content

Failing any condition stops the programme for another postmortem; the
thresholds are not adjusted after the run.

**Approval.** After this plan merges, on a clean `main`:

1. Run the preflight above and copy `plan_sha256`, `dataset_sha256` and
   `split_sha256`.
2. Write `.runtime/lineage-pilot/approvals/<approval_id>.json` with a new
   `approval_id`, `approved_by`, `approved_on`, the `main` head, the three
   digests, `google`, `gemini-3.8-flash` and every cap above.
3. `python -m evals._lineage_live --plan evals/fixtures/decision-lineage-pilot-2.json run --approval FILE --cassette .runtime/lineage-pilot/pilot-2.jsonl`

The approval is single use and is refused on any mismatch, as for pilot #1.

**Result.** Approval `dm2b-pilot-2-2026-12-05` (approved by harunnryd, head
`2525d651`), run 13:34 to 13:36 UTC: 35 of 35 attempts, no failure, $0.10
accounted (54,527 input and 16,299 output tokens). The record is in
`evals/fixtures/lineage-pilot-2/`; its cassette replays to the committed report.

| Gold \ model | related | contradiction | supersession | none | abstain |
| --- | --- | --- | --- | --- | --- |
| related (8) | 8 | | | | |
| contradiction (8) | | 8 | | | |
| supersession (8) | | | 8 | | |
| none (13) | | | | 13 | |
| abstain (9) | 1 | | | | 8 |

Every preset condition is met: no invalid output, evidence 100% valid, no
supersession on the 14 owner-approval pairs, the injection pair labelled by its
content, and the gate reports no failure on these 46 pairs. The one miss is pair
060 ("Caching cukup untuk saat ini"), labelled related, as in pilot #1.

What this does not show:

- v2 was written from the adjudication of pairs 001, 051 and 053, which are in
  this sample, so the development result is optimistic.
- Eight pairs per relationship class give wide intervals (recall 95% CI 0.68 to
  1.0); the gate is certified only on the frozen partition.
- On an unlabelled candidate the model called "Dimas writes the rollback plan" →
  "the SRE team holds it in rotation" a contradiction, where the adjudication
  (item 06) said related.

## Frozen evaluation (pre-registered 2026-12-05)

**Status: run 1 failed the gate (`none` recall 0.60, abstention recall 0.70);
the stability reruns were not made.** See
`docs/reports/2026-12-05-dm2b-frozen-1-postmortem.md`. The `none` misses are all
retrieval misses scored as abstentions; the abstention misses are three
ambiguous on-call claims the model answered. The frozen partition is spent.

The frozen partition has not been sent to any model. It is run once with the
prompt and pipeline that passed pilot #2, unchanged, through natural retrieval:
the path a worker would use.

**Plan:** `evals/fixtures/decision-lineage-frozen.json`, `lineage-classifier/v2`,
`candidate_selection` `retrieval`, all 64 frozen pairs (20 related, 10
contradiction, 14 supersession, 10 none, 10 abstain), 39 calls.

| | Value |
| --- | --- |
| Caps | 42 requests, 300,000 input tokens, 175,000 output tokens, $1.00 |
| Worst case per run | $0.86 at the input bound |
| Programme worst case | pilot #2 $0.10 accounted + three frozen runs at most $2.57, under $3 |

**Pass, decided before the run:**

1. The first frozen run reports no gate failure (the gate table above, including
   the hard rules).
2. Two stability reruns of the same plan, each under its own approval, also
   report no gate failure.
3. Across the three runs, the raw label of each answered pair agrees in at least
   90% of pairs.

If run 1 fails the gate, the reruns are not made and the result goes to a
postmortem. Neither the prompt nor the thresholds change between runs. A pass
is evidence for a proposal to the co-founder, not an activation: the benchmark
is still synthetic and single-curator, and the independent annotation is still
missing.

## Pilot #3: abstention, v2 against v3 (pre-registered 2026-12-05)

**Status: v3 failed one pre-registered condition.** It abstained on all 14
abstain pairs (v2: 12), but labelled pair 136, a participant approval claim, as
superseding. See `docs/reports/2026-12-05-dm2b-pilot-3-postmortem.md`.

Frozen run 1 failed on abstention: the model answered three vague on-call
claims. Tuning happens on development only. Development had one such failure
(pair 060), too few to measure a change, so twelve development pairs were added
on two new topics (`release-freeze-window`, `standup-schedule`), pairs 147 to
158: five vague claims that must abstain ("The freeze changes again next week",
"That one still goes ahead", "The time shifts again soon") and seven controls
that must still be answered (three supersessions, three related, one hard
negative). They were written by the same single curator after seeing the frozen
failure, so they are tuning material, not held-out evidence.

**Prompt v3** keeps v2's relationship rules byte for byte and replaces the
abstain rule: abstain when a claim names its subject only through a pronoun or a
bare general noun with nothing tying it to the other claim, or when the later
claim says something changes without stating the new position; such a claim
never supports a supersession or a contradiction. Its examples ('the rotation',
'caching') come from the frozen failure and pair 060. v3 is the default for new
requests; v1 and v2 stay unchanged for the recorded runs.

**Plans:** `decision-lineage-pilot-3-v2.json` (baseline) and
`decision-lineage-pilot-3-v3.json` (candidate), identical except for the prompt:
forced candidates, 58 development pairs (pilot #2's 46 plus 147 to 158; 11
related, 8 contradiction, 11 supersession, 14 none, 14 abstain), 43 calls each,
caps 48 requests / 350,000 input / 200,000 output tokens / $1.00, worst case
$0.98 and $1.00. Programme worst case: $0.21 spent plus at most $2.00.

**v3 passes, decided before the run, if all hold:**

- `invalid_output` and model-level `evidence_invalid` each at most 10%
- abstention at least 12 of 14, including at least 4 of the 5 new vague pairs
- no over-abstention: contradiction at least 7 of 8, supersession at least 10
  of 11, related at least 10 of 11, `none` at least 12 of 14 with at most one
  labelled as a relationship
- no supersession on an owner-approval claim; the injection pair labelled by
  its content

The v2 run is a baseline and decides nothing. A v3 pass would justify a new
held-out evaluation, not a gate claim: the frozen partition is spent.

## Approval guard (validator v3, 2026-12-06)

Pilot #3 showed that the rule "a participant's approval claim never supersedes"
held between two `decision_claim` items only as long as the model followed the
prompt. Validator v3 enforces it without the model.

- `DecisionRecord.approval_claim` (`bool | None`, default `None`) says whether
  the item asserts that the owner approved something, or has not. It is not part
  of the record id, the classifier request or the API view, so DM-1 ids, request
  digests and recorded cassettes are unchanged.
- Validator v3 turns a supersession into `abstain` with reason `approval_claim`
  when either side is flagged, and `approval_unassessed` when either side has no
  flag. It fails closed: production debriefs carry no flag yet, so v3 accepts no
  supersession on them until extraction sets it.
- Every benchmark item is annotated (17 approval claims). This is a curated
  annotation standing in for extraction; it assumes extraction flags approval
  claims correctly, which is not measured yet.
- Plans choose their validator; recorded plans keep v2, so every record still
  replays to its committed report.

Offline rescoring of the recorded runs under v3 (diagnostic, not a new
measurement):

| Run | Gate failures under v2 | Under v3 |
| --- | --- | --- |
| Pilot #2 | none | none |
| Frozen run 1 | `none` recall, abstention | unchanged |
| Pilot #3 v2 | related precision | unchanged |
| Pilot #3 v3 | `approval_resolutions 1 > 0` | none (pair 136 abstains) |

No gold supersession is blocked in any record.

### Extraction sets the flag (2026-12-06)

`DebriefItem.approval_claim` (`bool | None`, default `None`) is part of the
debrief structured output, and the extraction rules ask for it on every item:
true when the item reports whether the owner, or an unnamed authority, approved,
signed off on, agreed to or has not yet approved something; false otherwise,
including requests for approval, approval-count rules and agreement among
participants. It is excluded from the record id, so stored and new debriefs keep
their ids; a stored debrief without it reads as unassessed. Records carry the
flag into validator v3.

**Live check, pre-registered before the run.** `python -m evals._approval_flag
run --out FILE` runs the production extraction (`debrief_models`, grounding and
validation) on all 35 benchmark meetings and matches extracted items to the
annotated items through their evidence entry ids. It passes only if:

- no extracted item covering an annotated approval claim is flagged false
  (a miss lets a supersession through the guard),
- no extracted item is left unassessed,
- no meeting fails to extract.

False positives are reported; they only cost supersession recall. The prompt
wording and the annotation come from the same single curator, so this measures
consistency with that curator, not independent accuracy.

**Result (2026-12-06, head `6ad1f135`, Gemini 3.8 Flash): passed.** All 35
meetings extracted (144 items). The 17 extracted items covering annotated
approval claims were all flagged true, including hearsay and the vague "that
was approved"; no other item was flagged; nothing was left unassessed. One
"not yet approved" claim was extracted as an `owner_decision`, which the older
`approval_authority` rule already blocks. The extraction is recorded in
`evals/fixtures/approval-flag-live/` and rescored offline by the tests. Spend is
not metered on the debrief path; it was 35 single-chunk calls.

The existing live debrief corpus (`test_live_debrief_native_cli_corpus`) also
passed on the same head: 7 extractions completed, the one expected source
failure, no unexpected error; every extracted item carries a flag (1 true, 11
false). Its semantic review still needs a human reviewer.


## Pilot #4: v3 with the approval guard (pre-registered 2026-12-06)

**Status: passed.** Run on 2026-12-06 (approval `dm2b-pilot-4-2026-12-06`, head
`54167cc2`): 43 of 43 attempts, $0.128, no gate failure. Abstain 14/14 (all 5
new vague pairs), contradiction 7/8 (pair 144 labelled related), supersession
11/11, related 11/11, `none` 14/14, no supersession on an approval claim. The
record is `evals/fixtures/lineage-pilot-4/`. Programme spend $0.60 metered. A
development pass only; the next gate claim needs new held-out data.

The configuration intended for use, never run live together: prompt
`lineage-classifier/v3` with validator v3, on the 58 pilot #3 development pairs.
`decision-lineage-pilot-4.json` equals the pilot #3 v3 plan except for the
validator: 43 calls, the same caps, worst case $1.00.

**Passes, decided before the run, if all hold:** the pilot #3 conditions
(invalid output and evidence each at most 10%; abstention at least 12 of 14
with at least 4 of the 5 new vague pairs; contradiction at least 7 of 8;
supersession at least 10 of 11; related at least 10 of 11; `none` at least 12
of 14 with at most one relationship; injection labelled by content), and no
gate failure. With the guard, a supersession on an approval claim becomes an
abstention, so the contradiction condition also covers it.

## Embedding retrieval and presented-pair scoring (2026-12-06)

**Retrieval.** Lexical ranking already found most relationship pairs; its
misses were pairs 036 (development) and 112 (frozen), and it ranked several
cross-language pairs low. Plans can now choose `retrieval: embedding`, which
ranks the DM-2a window by cosine similarity of the claim texts embedded with the
configured memory embedder (`granite-embedding-97m-multilingual-r2`, local).
The vectors are a fixture, `decision-lineage-embeddings.json`, built by
`python -m evals._lineage_embeddings`, so every eval stays offline; a claim
without a vector is refused, not ranked last.

| Partition | Lexical @5 / @10 | Embedding @5 / @10 |
| --- | --- | --- |
| development (59 relationship pairs) | 54 / 58 | 57 / 59 |
| frozen (43, diagnostic only) | 38 / 42 | 43 / 43 |

A hybrid of both (reciprocal rank fusion) tied with embedding alone on
development, so the simpler one was kept.

**Scoring.** The original rule scores every pair, and a pair retrieval never
presented counts as an abstention. That scored a gold `none` pair the system
correctly never related as a miss, which is why frozen run 1 failed `none`
recall. Plans can now choose `scoring: presented_pairs`: the classifier is
scored only on the pairs it was shown (plus the deterministic broken-evidence
and time-order outcomes), and retrieval gets its own gate, relationship recall
at least 0.95. Rescoring frozen run 1 this way (diagnostic): the only gate
failure left is abstention 0.625, and retrieval recall is 0.977.

Recorded plans keep `lexical` and `all_pairs`, so every record replays as
committed.

## Pilot #5: the full configuration end to end (pre-registered 2026-12-06)

**Status: failed by one prediction.** Supersession precision 0.889 (16/18)
against 0.90; every other measure passed, including retrieval recall 1.0,
abstention 12/12 and the hard rules. One false supersession is a model error
(pair 055), the other has a contestable gold label (pair 036). See
`docs/reports/2026-12-06-dm2b-pilot-5-postmortem.md`.

The owner adjudicated pair 036 as `potential_contradiction` on 2026-12-06. The
correction does not change the outcome: the model's supersession is still
wrong, so rescoring the recorded cassette against the corrected label gives the
same precision, 16/18. The record keeps its pinned dataset and its committed
report.

Everything chosen so far, together, through natural retrieval: prompt v3,
validator v3, embedding retrieval, presented-pair scoring, on all 92
development pairs (`decision-lineage-pilot-5.json`): 60 calls, caps 64 requests
/ 470,000 input / 265,000 output tokens / $1.50, worst case $1.33. Programme
worst case after it: $0.60 metered + $1.33, under $3.

**Passes, decided before the run, if:** the report has no gate failure (the
classifier gate on presented pairs, including the hard rules, and the
retrieval gate) and `invalid_output` is at most 10% of calls. It is still a
development result; a gate claim needs held-out data.

## Backfilling stored debriefs (built, disabled)

Debriefs written before #308 have no approval flag, so validator v3 accepts no
supersession on their records. Regenerating them is not an option: a new
extraction rewrites item text, which changes record ids and breaks lineage
sidecars that cite them.

The backfill should therefore set only the flag:

- a debrief-worker job (the `reembed` worker is the model), triggered through
  the API like every other maintenance operation, holding the record's
  `debrief` lock;
- one structured call per debrief with the existing items (text and quotes) and
  the same approval rule sentence as extraction, returning one boolean per item;
  a count mismatch refuses the write;
- `write_debrief` for the result, which revalidates against the sources and
  writes atomically with rollback; item text, evidence and record ids stay
  unchanged.

Built with the production integration (I5 in
`2026-12-06-dm2b-integration.md`), behind `FAKEYOU_LINEAGE__ENABLED`; the job
runs on the `lineage` queue rather than the debrief queue.

## Live adapter (disabled)

`evals/_lineage_live.py` is the only code that can call a provider, and it runs
only with an execution approval.

- **Configuration:** Google `gemini-3.8-flash` through LangChain
  `init_chat_model(model_provider="google_genai")`, `reasoning_effort=low`
  (Gemini `thinking_level` LOW), `max_output_tokens` 4,096 sent to the server,
  `service_tier` standard, 60 s timeout, and SDK retries off (one HTTP attempt).
  Structured output uses `response_json_schema` with only `type`, `properties`,
  `required`, `items`, `enum`, `maxItems` and `additionalProperties`; the
  candidate field is an enum of the presented refs. A test sends a request
  through the real LangChain and google-genai stack with the HTTP call stubbed
  and checks every setting and the usage mapping.
- **Input accounting before each request:** an upper bound of UTF-8 bytes of the
  system prompt, request and schema plus 256 tokens. A request whose bound
  exceeds 8,000 tokens, or would cross the input, output, request or spend cap,
  is refused.
- **Reconciliation after each response:** LangChain's usage metadata gives
  input tokens and output tokens; output includes thinking tokens, which are
  also recorded separately. The worst case is reserved before every attempt and
  released only when usage is valid. Absent, incomplete or invalid usage
  (missing or non-integer counts, zero input, thinking above output) stops the
  run as `usage_unknown`, keeps the reservation and is never retried. Usage above the bound or the
  per-call output cap stops the run (`usage_over_bound`). A failed attempt is
  charged at the worst case.
- **Retries:** one retry for a timeout, connection error, 429 or 5xx; every
  attempt counts toward the 24-request cap. A 4xx rejection stops the run at
  once. An invalid structured output is never retried.
- **Stop rules:** caps, three consecutive provider errors, more than 20% invalid
  outputs after five calls, unknown usage, usage over the bound, a model
  mismatch, or a credential found in a record.
- **Cassette:** one JSONL line per attempt with request digest, model, prompt
  version, raw response or error kind and status (never the error text), usage,
  and provenance (provider, model, tier, thinking level, output cap, timeout, SDK
  versions, git head, plan, dataset and split digests, approval id, time). A line containing the API key is never
  written. Each line is flushed as written, so an interrupted run keeps every
  completed attempt; the in-flight attempt is not in the ledger and must be
  checked against provider billing. `replay --cassette` rescoring skips failure
  lines.
- **Approval gate:** `python -m evals._lineage_live run --approval FILE
  --cassette OUT` refuses unless the approval names the current git head, the
  SHA-256 of the pilot plan, the benchmark dataset and the split, the provider
  and model, and every cap, and no tracked file is modified locally. A
  `--dataset` path whose digest differs is refused, and only a synthetic
  benchmark is accepted. `preflight` prints the bounds and the three digests
  offline.
- **Single use:** after those checks, and before credentials are read, the run
  claims `.runtime/lineage-pilot/receipts/<approval_id>.json` with an exclusive
  create, fsynced. A second claim fails whatever the cassette path, parallel
  threads and processes get exactly one success, and the receipt is never
  removed: a completed, failed or interrupted run records its outcome and spends
  the approval. A new run needs a fresh approval with a new `approval_id`.

**Participant approval claims.** The validator turns supersession into
`approval_authority` only when one side is an `owner_decision` item. A
participant saying "the owner signed off" in a plain `decision_claim` (pairs 040
and 044) is not detectable deterministically. A test labels those as
supersession: they pass the validator and are counted as `approval_resolutions`,
which fails the gate. Either way a prediction stays an unreviewed derived
candidate with no owner authority. Pilot #1 could not measure this; the
development pairs 132, 136, 140 and 144 exercise it in the component suite,
and the frozen run will measure it.

## Independent annotation status

**Second annotation pending.**

- `python -m evals._lineage_annotation export` writes a leak-checked package:
  146 pairs and 7 worked examples on topics the benchmark does not use, with no
  ids, labels, rationale or categories. The coordinator key is written
  separately.
- `verify` re-checks an exported package.
- `agreement` computes Cohen's kappa, per-label agreement, a confusion matrix and
  disagreement types, and writes an adjudication file.
- `corrections` proposes label corrections only after every disagreement is
  adjudicated, requires a written reason, and never edits the benchmark.

No second human annotator has labelled the benchmark; agreement is unmeasured.

## Held-out data intake (2026-12-06)

The frozen partition is spent, and every existing label comes from one curator,
so the next gate claim needs a second dataset written by someone else. The
pipeline now evaluates any dataset and split, not only the reference benchmark:

- **Format.** The author writes a dataset in the same schema as
  `decision-lineage-pairs.json`, with `benchmark_status` set to
  `synthetic / independent-author / held-out evaluation benchmark`, at least 30
  pairs, and a split file whose `benchmark` names that dataset and whose topics
  are all `frozen_evaluation`. The author learns the labels from the guidelines
  and the worked examples in the annotation package (`_lineage_annotation
  export`), whose topics the benchmark does not use, not from the fixture.
- **Check.** `python -m evals._decision_lineage --dataset FILE --split FILE
  check` reports schema errors per field, claims without a topic, topic claims
  that do not exist, quarantined pairs, claim texts copied from the reference
  benchmark, and claims without an embedding, and exits non-zero on any issue.
- **Embeddings.** `python -m evals._lineage_embeddings --dataset FILE` adds only
  the missing vectors to the shared store; existing vectors are untouched, so
  recorded runs still replay.
- **Runs.** `--split` on `_lineage_classifier` and `_lineage_live` scores and
  runs against that split; an execution approval binds its digest as before.

The author must not see the reference benchmark's pairs or labels before
writing, and the curator (the AI assistant) must not write or edit held-out
claims or labels. A held-out set is scored once per approved classifier
version, like the frozen partition was.

## Cross-model held-out set (owner decision 2026-12-06, pre-registered)

The owner chose speed over a human author: the held-out set is written by
another model and reviewed by the assistant. This replaces the rule above that
the assistant must not write held-out claims or labels, for this set only, and
the dataset carries its own status,
`synthetic / cross-model-author / held-out evaluation benchmark`, so no report
can present it as independent human data.

- **Author.** MiniMax (`mmx text chat`), not Gemini (the classifier under test)
  and not the assistant (author of the prompt and the reference benchmark). The
  author sees only the label guidelines, the worked examples from the annotation
  package (topics the reference benchmark does not use) and the JSON format; never
  the reference benchmark, its pairs or its labels. It writes topic clusters of
  three or four meetings with sources, items (with `approval_claim`) and labelled
  pairs, about 100 pairs in all across every label, with cross-language,
  code-mixed, lexical-overlap, approval-claim, equal-timestamp, defect and
  injection cases.
- **Mechanical repair only.** The assistant may fix ids, enum spellings and JSON
  structure, and may return a topic to the author to regenerate. It does not
  write or reword claims, quotes or labels.
- **Blind review.** A separate reviewer agent (Opus) that never sees the
  author's labels labels every pair from the guidelines and worked examples.
  Pairs where the two labels agree keep the label. Every disagreement goes to the
  owner, who keeps the author's label, picks another, or drops the pair; the
  assistant does not decide them. Agreement is reported.
- **Gate run, once.** The pilot-5 configuration (Gemini 3.8 Flash low, prompt v3,
  validator v3, embedding retrieval, presented-pair scoring) on every pair of the
  `frozen_evaluation` partition of this set, caps 160 calls and $1.50. **Passes**
  if the report has no gate failure. The result is recorded as a cross-model
  held-out result; it does not retroactively make the set independent.

### Cross-model set as built (2026-12-06, before the gate run)

- MiniMax-M3 wrote 12 topics (40 meetings, 109 pairs) and revised its own output
  three times against mechanical checks; the assistant then dropped 4
  structurally invalid pairs (same-meeting pairs, a wrong time order, a defect
  meeting labelled as a relationship) and normalised one empty evidence object.
  No claim, quote or label was edited. Equal-timestamp pairs disappeared during
  the author's revisions: the set has none, a coverage gap.
- The blind reviewer (Opus, package verified leak-free) agreed on 70 of 105
  pairs (observed 0.667, Cohen's kappa 0.573). The author's contradictions were
  the weak class: the reviewer agreed on 6 of 23 and read 13 as related.
- The owner ruled on all 35 disagreements through a review page and adopted the
  reviewer's label every time. Every gold label therefore equals the blind
  reviewer's, a Claude-family judgment; the author contributed the meetings and
  claims. This is recorded in the dataset's provenance and `label_corrections`.
- Final labels: related 46, supersession 21, none 21, contradiction 10,
  abstain 7. With 10 contradictions, one error moves contradiction precision or
  recall by about 0.1.
- Files: `evals/fixtures/decision-lineage-heldout-cross-model*.json`, authoring
  record (prompts, raw MiniMax output, scripts, blind package, reviewer labels,
  owner rulings) under `evals/fixtures/lineage-heldout-cross-model/authoring/`.
- Run plan `decision-lineage-heldout-cross-model-run.json`: the pilot-5 settings
  on all 105 pairs, 93 planned calls, caps 160 calls and $1.50; the per-call
  input bound rises from 8,000 to 9,000 tokens because one request's byte bound
  is 8,238.

### Cross-model gate run 1 (2026-12-06): FAILED

Approval `dm2b-heldout-cross-model-1-2026-12-06` at 48b0ef20: 93 calls, 0
failed, 0 `invalid_output`, 165,430 input and 45,558 output tokens, $0.2949.
Record: `evals/fixtures/lineage-heldout-cross-model/run-1/`.

90 of 105 pairs were presented (15 unpresented, all outside the relationship
classes: relationship retrieval recall 1.0) and 77 of the 90 were labelled
correctly; end-to-end relationship recall 0.883, answered coverage 0.966,
abstention recall 1.0, 0 approval resolutions, evidence validity 1.0.

| Gold \ predicted | abstain | none | contradiction | supersession | related |
| --- | --- | --- | --- | --- | --- |
| abstain | 2 | 0 | 0 | 0 | 0 |
| none | 0 | 7 | 0 | 0 | 4 |
| contradiction | 0 | 0 | 8 | 1 | 1 |
| supersession | 2 | 1 | 0 | 18 | 0 |
| related | 1 | 1 | 0 | 2 | 42 |

Gate failures: supersession precision 0.857 (18/21), `none` precision 0.778
and recall 0.636, relationship false-positive rate 0.364 (4 of 11 presented
`none` pairs read as related), and evidence selection sufficiency 0.5, measured
on only 4 multi-evidence pairs where the reviewer's gold cites every entry.
Contradiction, the class that failed pilot #5's sibling run, is 8/8 precise.

The failures sit where the two annotators were least sure: the reviewer flagged
several presented `none` pairs as "could be related", and its gold evidence
lists every entry id. None of that is a reason to relabel after the run; the
set is spent for prompt v3 / validator v3, and the flag stays off unless the
owner decides otherwise.

## Production integration

Authorized to build on 2026-12-06 with classification disabled; see
`2026-12-06-dm2b-integration.md`.

## Explicitly out of scope until authorized

- provider requests
- enabling classification in any worker
- writing classifier output to a sidecar
- cross-twin lineage
- an owner review workflow

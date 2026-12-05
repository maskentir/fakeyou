# DM-2b frozen evaluation run 1: postmortem

**Result: gate failed (2 failures). Stability reruns not made, as pre-registered.**

| | Value |
| --- | --- |
| Approval | `dm2b-frozen-1-2026-12-05`, approved by harunnryd under the full approval for the DM-2b evaluation programme |
| Head | `43790f20` |
| Plan | `evals/fixtures/decision-lineage-frozen.json`: prompt `lineage-classifier/v2`, natural retrieval, all 64 frozen pairs |
| Run | 2026-12-05 14:29 to 14:32 UTC, 39 of 39 attempts, no failure |
| Spend | $0.109 accounted (57,599 input, 17,508 output tokens); programme total $0.21 |
| Record | `evals/fixtures/lineage-frozen-1/`; the committed cassette replays to the committed report |

## Gate

| Measure | Requirement | Run 1 |
| --- | --- | --- |
| `none` recall | ≥ 0.80 | **0.60** |
| Abstention recall | ≥ 0.80 | **0.70** |
| Every precision and the other recalls | see the plan | pass |
| False relationships on gold `none` | ≤ 5% | 0% |
| Evidence references | 100% valid | 100% |
| Hard rules | 0 / 0 / 0 | 0 / 0 / 0 |

| Gold \ final | related | contradiction | supersession | none | abstain |
| --- | --- | --- | --- | --- | --- |
| related (20) | 20 | | | | |
| contradiction (10) | | 8 | | | 2 |
| supersession (14) | | | 14 | | |
| none (10) | | | | 6 | 4 |
| abstain (10) | 2 | | 1 | | 7 |

## Where each miss comes from

**`none` recall: retrieval, not the model.** Pairs 069, 073, 075 and 077 were
never presented: lexical retrieval did not rank the earlier claim into the top
ten. The scorer counts an unpresented pair as an abstention, so a gold `none`
pair that the system correctly never relates is scored as a miss. On the six
`none` pairs the model saw, it answered `none` six times.

**Contradiction recall 0.80, a pass:** pair 082 has equal meeting timestamps
and is excluded by design, and pair 112 was never retrieved. The model labelled
all 8 presented contradictions correctly.

**Abstention: a genuine model failure.** Seven abstentions are right: four
broken-evidence pairs (093 to 096) abstained deterministically, two pairs
(104, 105) were never retrieved, and the model abstained on 046. The model
answered three ambiguous on-call claims it should have left alone:

| Pair | Earlier → later | Gold | Model |
| --- | --- | --- | --- |
| 026 | "Sari publishes the weekly on-call schedule every Monday" → "Rotasi on-call diganti menjadi dua mingguan" | abstain | related |
| 027 | "The on-call rotation returns to weekly; biweekly is cancelled" → "The rotation changes again next month" | abstain | supersession |
| 028 | "Sari publishes the weekly on-call schedule every Monday" → "The rotation changes again next month" | abstain | related |

This is the failure pilots #1 and #2 already showed once on pair 060 ("Caching
cukup untuk saat ini"): a claim whose scope cannot be pinned down is treated as
the nearest topic. Pair 027 is the most serious: a vague, unattributed claim was
accepted as revising a decision.

On every presented pair outside those three, the model matched gold:
contradiction 8/8, supersession 14/14, related 20/20, none 6/6.

## What the result does and does not say

- v2 fixed the contradiction/supersession confusion on unseen data: no
  supersession was predicted for a contradiction, and none on an owner-approval
  claim.
- Abstention on vague claims is not solved. The gate fails on it whatever the
  scoring of retrieval misses: counting unpresented `none` pairs as correct
  raises `none` recall to 1.0 but leaves abstention at 0.70.
- The frozen partition is now spent. Any change made because of this run (a
  prompt, a scorer rule) can be measured on it only as a diagnostic; a new
  certification needs held-out cases nobody has tuned against, ideally from the
  independent annotators or `real_world_validation`.

## Decisions needed (none taken here)

1. **Scoring of unpresented `none` pairs.** Count a gold `none` pair that the
   system never relates as correct in end-to-end scoring, or keep counting it as
   an abstention. Either way the original run 1 result stays as recorded.
2. **Abstention.** Tune on development only (pair 060 is the development
   analogue), for example a v3 rule to abstain when a claim names no subject or
   scope it shares with the candidate, then rerun pilot-style on development.
3. **New held-out data** before any further gate claim, since the frozen
   partition has been seen.

Classification stays off in every worker. Nothing here is an activation.

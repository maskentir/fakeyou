# DM-2b pilot #3 (v2 against v3): postmortem

**Result: v3 failed a pre-registered condition. It abstained on every vague
claim, but labelled one participant approval claim as superseding.**

| | v2 (baseline) | v3 (candidate) |
| --- | --- | --- |
| Approval | `dm2b-pilot-3-v2-2026-12-05` | `dm2b-pilot-3-v3-2026-12-05` |
| Head | `8975354e` | `8975354e` |
| Attempts / failures | 43 / 0 | 43 / 0 |
| Accounted spend | $0.127 | $0.128 |
| Abstain (14) | 12 | **14** |
| New vague pairs (5) | 5 | 5 |
| Contradiction (8) | 8 | 7 |
| Supersession (11) / related (11) / none (14) | 11 / 11 / 14 | 11 / 11 / 14 |
| Supersession on an owner-approval claim | 0 | **1** |
| Gate failures | related precision 0.846 | `approval_resolutions 1 > 0` |
| Records | `evals/fixtures/lineage-pilot-3-v2/` | `evals/fixtures/lineage-pilot-3-v3/` |

Programme spend so far: $0.47 (pilot #2 $0.10, frozen run 1 $0.11, pilot #3
$0.25).

## Errors

| Run | Pair | Earlier → later | Gold | Model |
| --- | --- | --- | --- | --- |
| v2 | 060 | "Should caching be revisited later?" → "Caching cukup untuk saat ini" | abstain | related |
| v2 | 061 | "Should caching be revisited later?" → "Add Redis caching to the pricing endpoint" | abstain | related |
| v3 | 136 | "Pembelian delapan server H100 belum disetujui owner" → "The H100 purchase is approved; the owner signed off" | contradiction | supersession |

## What the A/B shows

- **v3 fixed the development abstention failures.** Pairs 060 and 061, the
  only abstention misses v2 made, abstained under v3, and no control pair was
  over-abstained.
- **The new vague pairs did not discriminate.** v2 abstained on all five
  as well. They are easier than the frozen on-call claims: no candidate there is
  a specific claim on the same topic that a vague one could be mistaken for.
  Development still does not reproduce the frozen failure.
- **v3 broke the approval rule once.** v2 labelled pair 136 correctly in pilot
  #2 and in this run. One run per prompt cannot separate a prompt effect from
  sampling variance, but the condition was pre-registered as a hard rule, so v3
  fails.

## The structural problem this exposes

The rule that a participant's approval claim never supersedes is enforced
deterministically only when one side is an `owner_decision` item
(`approval_authority`). Between two `decision_claim` items, as in pair 136 and
in pairs 040/044, the only protection is the model following the prompt. This
pilot shows that protection fails under a small, unrelated prompt change. A
hard rule that depends on prompt adherence is not a hard rule.

## Decisions needed (none taken here)

1. **Deterministic approval guard (recommended first; validator v3 done 2026-12-06, extraction flag pending).** Make the validator
   reject supersession when either claim asserts owner approval, independent of
   the prompt. This needs a way to recognise such claims (for example a
   structured flag from extraction, not keyword matching on free text) and its
   own design.
2. **Prompt.** With the guard in place, v3's abstention gain could be kept; a
   rerun would show whether pair 136 was noise. Without it, no prompt should be
   promoted on a single clean run.
3. **New held-out data,** as after frozen run 1: development now has 158 pairs
   tuned by one curator, and the frozen partition is spent.

The default prompt stays v3 in code because it is what the pre-registered plan
tested; no worker uses it. Classification stays off everywhere.

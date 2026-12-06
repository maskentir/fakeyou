# DM-2b pilot #5 (full configuration, end to end): postmortem

**Result: failed one pre-registered condition by one prediction.**
Supersession precision was 0.889 (16 of 18) against a 0.90 gate.

| | Value |
| --- | --- |
| Approval | `dm2b-pilot-5-2026-12-06`, head `4345a796` |
| Configuration | prompt v3, validator v3, embedding retrieval, presented-pair scoring, natural retrieval |
| Pairs | 92 development; 82 presented or deterministically resolved, 10 never presented |
| Run | 60 of 60 attempts, no failure, no invalid output, $0.180 |
| Record | `evals/fixtures/lineage-pilot-5/` |

Programme spend: $0.78 metered.

## Gates

| Measure | Result |
| --- | --- |
| Relationship retrieval recall | 1.0 (every relationship pair presented) |
| Abstention recall | 1.0 (12/12) |
| `none` | 8/8 presented |
| Hard rules (time order, approval, broken evidence) | 0 / 0 / 0 |
| Supersession precision | **0.889** (16 of 18) |

## Errors on presented pairs

| Pair | Earlier → later | Gold | Model |
| --- | --- | --- | --- |
| 036 | "Hiring is frozen for Q4" → "Dua posisi SRE dibuka bulan ini" | related | supersession |
| 055 | "Log billing tetap di Elasticsearch, tidak dipindah ke S3" → "Dimas sets the S3 lifecycle policy for billing logs" | contradiction | supersession |
| 083 | "Internal services use REST instead of gRPC" → "Layanan internal memakai gRPC; REST hanya untuk API publik" | supersession | contradiction |
| 056 | "What will S3 storage cost?" → "Dimas sets the S3 lifecycle policy for billing logs" | related | none |

Pairs 079, 080 and 081 have equal meeting times and are excluded by design;
they are scored as abstentions, as in every earlier run.

## What it shows

- **Retrieval is solved on development.** Embedding retrieval presented every
  relationship pair, including pair 036, which lexical ranking never found.
- **Abstention and the approval rule held** in natural retrieval, not only with
  forced candidates.
- **Pair 055 is a genuine model error.** The later claim carries no change
  marker, so v3's rules call it a contradiction.
- **Pair 036's gold label is contestable.** Opening two SRE positions during a
  Q4 hiring freeze can be read as a conflict, not a compatible follow-up. It was
  never shown to a model before this run. The owner adjudicated it as
  `potential_contradiction` on 2026-12-06 (recorded in `label_corrections`).
  The model's supersession is still wrong under that label, so the pilot
  stays failed at 16/18.
- With 18 supersession predictions, one error moves precision across the 0.90
  gate. Development is too small to tell a real gap from noise at this margin.

## Decisions needed (none taken here)

1. ~~Adjudicate pair 036~~: done 2026-12-06, `potential_contradiction`; the
   outcome is unchanged.
2. Accept the configuration as the candidate for held-out evaluation, or tune
   again on development first. Tuning on 055-like pairs risks fitting the
   remaining handful of development errors.
3. New held-out data remains the blocker for any gate claim.

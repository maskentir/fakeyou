# Realtime turn redesign: overlap speech, judge, and generation

**Status: proposed for owner approval.** Merging this note approves the
direction and slice order below. It implements nothing. Implementation starts
only after this merges.

## Why this exists

The twin currently *feels* like a bot because its turn-taking is serial:
speech ends → STT finalizes (~1.1s) → judge decides (~0.8s) → planner
generates (TTFT p50 1.55s fresh) → first sentence speaks. Measured
speech_stopped→first-audio p50 is 4.119s scripted / 4.919s fragmented
(#415), against a 3.5s target. The pieces are individually reasonable; the
architecture wastes the user's speaking time, which modern voice stacks
overlap by design. This note proposes redesigning the turn pipeline around
that overlap, keeping every safety property the current gate/judge/journal
architecture exists for.

## Evidence (live journals, all sessions)

Per-leg medians from journal timestamps (70 reply turns, 11 sessions):

- STT finalization (`speech_stopped→final`): ~1.1s at `endpointing=300`
- Judge decision after final: p50 0.82s (fresh path)
- Planner first-text after decision: p50 1.55s, prompt-size-insensitive
  (micro-benchmarked flat 0.9–1.1s from 2k→16k chars; structured schema
  adds ~0.5s)
- First text → first sentence: p50 0.04s (sentence streaming works)
- Draft-adopted turns (generation overlapped with judge only): final→PCM
  p50 2.49s vs 3.53s fresh — speculation already proves the overlap value,
  but drafts only start at the final event (`_participate` calls
  `_start_draft` before awaiting the judge), so generation never overlaps
  the utterance itself. Draft adoption is 69% (11/16); misses are now
  instrumented per-field (#423).

## How modern stacks do it (researched 2026-12-10)

- **Semantic turn-end, not fixed silence.** LiveKit turns Deepgram Flux's
  phrase-endpointing model (acoustic + semantic cues, `eager_eot_threshold`
  confidence) into turn detection while a separate VAD handles
  interruptions. Pipecat's default stop strategy is a semantic turn
  analyzer that must agree before the turn closes. OpenAI Realtime's
  semantic VAD scores end-of-turn probability from words and adapts its
  timeout (waits longer on trailing hesitation, fires sooner on completed
  sentences). All three decouple "user paused" from "user is done".
- **Pipelined streaming throughout.** STT interims feed the agent while the
  user is still speaking; LLM output streams token-by-token into sentence
  segmentation and TTS, so first audio follows the first complete sentence,
  not the full response. Interruption is a first-class signal (VAD cancels
  generation+playback immediately; semantics confirm asynchronously).
- **Speculation everywhere it is safe.** Judge/evidence/tool prefetch on
  interims, draft generation before turn-final, TTS connection pre-warm.

## Current architecture, mapped to those patterns

| Stage | Ours today | Modern pattern | Gap |
|---|---|---|---|
| Turn-end | Deepgram `endpointing=300` fixed silence | Semantic/material endpointing (Flux eager EOT, smart-turn models) | Fixed 300ms + server finalize ≈1.1s; merges/splits wrongly at pauses |
| Judge | Prefetched on interims (cache), decided on final | Early intent prediction | Drafts cannot start from the prediction — only from the final |
| Generation | Structured plan first, sentences stream during generation | Token-stream first sentence immediately | Sentence streaming exists, but generation starts after judge; TTFT is the floor |
| Gate | Claim-header gate during generation (draft-time book) | Guardrails async/staged | Replay of adopted drafts is ungated (headers discarded) |
| Interrupt | Judge-mediated barge-in | VAD-immediate cancel | Works, but mediated by full judge round-trip |

## Decision: target architecture (no native-audio rebuild)

Native audio models (GPT-Realtime/Gemini Live) are explicitly *not* proposed
for the core loop: our trust architecture (speech gate with citations,
speaker attribution, journaled evidence, debrief extraction) needs a text
transcript with diarization as its substrate. The redesign keeps Deepgram
STT + judge + gate + Cartesia TTS and changes *when* work starts and *what
is rechecked*, in slices:

### Phase 1 — Interim-triggered drafts with replay revalidation

- Start the speculative draft from the interim judge prediction (the
  prefetch cache already computes early-hold/reply predictions during
  speech), overlapping generation with the remainder of the utterance
  instead of only with the final judge call.
- Retain draft ClaimHeaders; at adoption, re-run `check_claim` /
  `check_sentence` against the **final** book/heard text before any draft
  sentence can speak. Prefix-containment adoption (interim→final
  cumulative growth) is allowed only under this revalidation, with the
  strict keys (transcript ids, evidence needs, owner claim, history)
  unchanged and mismatch fields journaled (#423) as the measurement.
- Acceptance: C-5 beats replayed live show adopted drafts speaking the
  revalidated sentences (zero stale assertions in sampled turns); draft
  adoption rate and final→PCM p50 reported from journal; gate verdicts on
  replay suites unchanged for non-draft turns.

#### Amendment from live evidence (2026-12-10, sessions `live-415-measure{,-2,-3}`)

Phase 1 as built (#425, completion-trigger follow-up #426) produced zero
interim-triggered drafts across the admitted live sessions (a third
session never left the lobby — no host present to admit the twin — and
measured nothing). Two structural reasons, both measured: the live
judge takes a median 2.5 s in session `live-415-measure-3` (n=21;
utterances are 2.5–3.5 s, so a prediction almost never completes before
the final),
and the interim prefetch path is gated off during user speech
(pending/voice-activity gates designed for barge-in judging). Polling
`completed()` at refresh (the #425 form) and completion callbacks
(#426) both wait on judge latency the utterance does not have.

Revised trigger: lexical addressing. The refresh node starts the
interim draft as soon as the interim window names the twin
(`window.names_twin`, already computed by `WindowSource`) and the twin
is not speaking. No judge call is needed to start generation (the
refresh node still prefetches when its pre-existing gates pass, which
only suppresses that side effect, not the trigger); the final
judge remains the admission authority, and bridge adoption stays
exact-match on the final text (prefix relaxation + ClaimHeader replay
revalidation remain the designed Phase 1b, measured by #423 mismatch
fields). Slot ownership rules from #426 stand: interim starts yield to
a live final draft, final starts yield only to a still-adoptable
interim slot, and draft-key history excludes the final's own entry
(recorded before the turn graph runs).

Phase 1b shipped as prefix-containment adoption with claim-less
revalidation: an interim draft whose spoken text is a word-boundary
prefix of the final text may be adopted when every buffered sentence
revalidates (`check_sentence` with no claim) against the final book;
otherwise it drops as `revalidation_failed` and the turn generates
fresh. Header-retaining revalidation (re-running `check_claim` with the
generation-time headers) remains the refinement if adoption metrics
show claim-less revalidation rejecting too much sourced speech. Two
latent defects found and fixed on the way: draft-key history excluded
the interim event id, which aliases the previous final's entry (now
excluded only for finalized draft events), and `_language_fragments`
double-prefixed the system-note opening, silently making every noted
request unbridgeable since #425. Live session
`live-415-measure-10` then showed the lexical trigger firing on the
first naming interim (1–2 words: language not yet detectable, draft
answering a fragment), so the trigger now requires at least four
interim words and the prefix bridge tolerates a one-sided absent
language note (both-present notes must still match).

### Phase 2 — Semantic turn-end evaluation (STT model variant)

- Evaluate Deepgram Flux (phrase endpointing + eager EOT) against nova-3 on
  recorded audio: final-latency distribution, utterance split/merge rate,
  Indonesian accuracy. **Blocking unknown:** Flux's published supported
  languages do not list `id`; if Indonesian transcription is absent or
  degraded, this phase is dropped and endpointing tuning on nova-3 is the
  fallback. No live switch without that comparison.
- Acceptance: split/merge rate and final-latency percentiles measured on
  the same recordings; switch only if both improve or hold.

### Phase 3 — Planner TTFT reduction (only if Phase 1 leaves a gap)

- Offline replay measurement of candidate draft models / prompt variants
  against recorded planner inputs (TTFT distribution + gate-verdict parity
  on the C-5 exchange set), then live A/B. Prompt-size trimming is already
  ruled out by measurement (#415 comment); structured-schema overhead
  (~0.5s) is the remaining known constant if a streaming-claims variant is
  designed.

## Explicitly not authorized

- Native-audio model adoption for the core loop (breaks gate/journal/
  diarization substrate).
- Removing or bypassing the speech gate, judge, or deterministic state
  path for latency (Phase 1 keeps all three; revalidation tightens, not
  loosens).
- Provider spend beyond the approved offline/recorded evaluations and the
  live sessions already used for C-5-class validation.

## Approval requested

Merging this note approves: the phase order above (1 → 2 → 3, each gated on
its acceptance data), the retention of judge+gate as synchronous authority
at speak time, and Phase 1 starting immediately. Anything beyond the turn
pipeline — memory, publication, providers beyond the STT variant
comparison — needs its own issue and decision.

# Twin conduct redesign: the twin must know its name, answer when spoken to, and never sound like a bot

**Status: proposed for owner approval.** Merging this note approves the direction,
the principles, and the slice plan below. It implements nothing. Each slice is its
own PR with tests, review, and live evidence.

## Why this exists

Live sessions `di3-live-3` (Gemini judge+reply) and `di3-live-4` (OpenAI judge+reply,
same room, same owner) proved the twin's in-meeting conduct fails the product bar:

- 9 silent turns in one session, including exact-name addressing at judge confidence
  0.95 (`Hello, Fakeyou Twin DI-3 AI.` twice, `Hello Fakeyou Twin DI3 AI. Or hello
  Harun.`). The twin introduces itself as "Harun Nur Rasyid's AI twin", shows as
  "Fakeyou Twin DI-3" on the roster, and only ever answered to "Fakeyou".
- "I'm not sure about that, so I'd rather not guess." spoken 8 times verbatim in
  one meeting — to "what's your name", "why did you respond late", "how do I call
  you" (5x), and the knowledge question. 8 of the twin's 11 spoken turns.
- One 11.3 s reply (judge 3.8 s outlier + reply model 8.4 s outlier,same scale inputs,
  no overlap, no queue — provider tail latency on Gemini flash-lite).
- OpenAI comparison: no blowup, but median final→first-audio ~3.0 s vs ~2.3 s on
  Gemini (ex-outlier), with the judge contributing ~2.2 s of it.

Four parallel read-only audits (silence policy, reply content, identity, input
quality) found the mechanisms; every load-bearing claim below carries its
file:line against `main@f9feeafb`. Severities are user-visible damage (P0/P1);
P2 collects opportunistic cleanup of dead rules found along the way.

## Correction to the earlier latency report

The reported 5.3 s "first interim to final" lag is likely an artifact, not a slow
endpoint: a stale `_Turn` merges utterances when a final arrives via the
transcript-final path without a `speechComplete` reset (input H1, probe-reproduced).
Do not cite that number until the reset is fixed and the metric re-measured. The
final→first-audio medians stand (turn end is unaffected by the merge).

## Findings ledger

### P0 — the twin does not know its own name (all observed silents trace here)

1. Judge listens only to the session `twin_name`. `join.py:342,379` passes
   `twin_names=[config.twin_name]`; persona `display_name` never reaches any
   addressing path. With roster "Fakeyou Twin DI-3" and self-intro "Harun", half
   of all addresses miss deterministically. (→ [#387](https://github.com/maskentir/fakeyou/issues/387))
2. Matching is casefold-only. STT "DI3" never matches configured "DI-3" in any of
   the four call sites (`turn_judge.py:241`, `moments.py:226`, `actor.py:1450`,
   `foundation/participation.py:30`), while stop-command tokenizers in the same
   file strip punctuation — two regimes for the same names.
3. At least five concurrent names for one entity (session name, persona display
   name, roster suffix, judge-history speaker, memory speaker) with no
   reconciliation and no agreement validation.
4. STT bias carries only the full session string (`join.py:476`), so the
   actually-spoken short form gets no bias and "DI three" never matches.

### P0 — silence is unappealable and the floor is rigged

5. Judge `stay_silent` is final. `decision_of` only downgrades reply→silent; no
   path upgrades silent→speak, and the fallback runs only on judge error, never
   on confident silence. (`participation_graph.py:87-91,114-119`)
6. Mid-sentence naming is not "named" under policy: `is_vocative` matches only
   line-start or second-and-final word, so "Hello, Fakeyou Twin DI-3 AI." falls to
   the 0.85 unnamed floor instead of 0.60. One 0.70–0.84 confident reply is
   silenced by construction.
7. The judge prompt never lists owner names while the deterministic flag treats
   owner-vocative as naming the twin — prose and list contradict; the model can
   resolve to `unclear` → silent.
8. A wake phrase silently evicts twin/owner names from the deterministic path
   while the judge still sees both: two layers, two different name sets.

### P0 — the twin can only say one thing when it matters

9. Self-knowledge has no basis slot. Identity/small-talk/session-meta answers have
   no citable evidence by design, so they pass only by header lottery
   (`meta`+`none`, no refs, no numbers, twin voice) — otherwise `unbased_claim`.
10. The fallback is one invariant string with no memory, rotation, or variation;
    the blocked sentence is discarded and never journaled, so the loop is
    undebuggable and repeats forever.
11. First block sticks and kills the rest of the reply: one bad sentence voids the
    good ones, then the fallback fires because `_spoken == 0`.

### P1 — input path makes the twin look slow and deaf

12. Interim fan-out is structural (~5.6 judge calls per final): every interim runs
    the full turn graph plus a prefetch (`actor.py:1535-1568`,
    `turn_graph.py:521-524,537-551`); superseded prefetches are never cancelled
    (`turn_judge.py:393-400` only prunes done tasks); a 4-slot semaphore
    (`turn_judge.py:39`) with 4.0 s timeout (`settings.py:422`) means a final
    judgement can queue behind stale work. Cost and latency driver at once.
13. One serial voice lane (`turn_feed.py:111-122`): finals queue behind interim
    graph runs, exactly when speech is densest.
14. Provider confidence is dropped at the STT boundary (`transcript.py:73-82`,
    `muse.py:440-443` read only transcript+final); mishears get full treatment
    — reply, barge-in yield, or quoting — with only a prompt sentence about
    mishearing (`turn_judge.py:44`) as mitigation.
15. Overlap-duplicate suppression eats legitimate repeats: a user repeating a
    question louder because the twin seemed deaf matches the suppression
    predicate exactly — a self-reinforcing deaf loop.

### P1 — gate overreach beyond the fallback

16. `meta` with refs or any number is unsayable (`speech.py:234-235,266-267`);
    voice/stance rules add header traps for opinions (`speech.py:222-230`);
    a shared 6-shingle with brief objectives kills echoes (`speech.py:289-292`).
    Legitimate hedged answers die here.
17. Opener fires only on evidence turns (`turn_graph.py:1260-1264`); other turns
    get dead air then the canned line, with the cue firing at +2.0 s
    (`thinking_cue.py:131-148`, `settings.py:411-412`) — structurally the worst
    turns for perceived latency.
18. `others_speaking` pre-empts the judge with a 500 ms hangover
    (`participation_graph.py:184-186`, `voice_activity.py:30,212-216`);
    backchannel flag kills even addressed replies (`participation_graph.py:90-91`).

### P2 — dead rules and contradictions (cleanup inside the slices)

19. "Do not repeat yourself" is a dead instruction (no mechanism); the template
    contradicts its own style rule; `silent`/`ack` intents share the gate with no
    carve-out; proactive quota gates interjections to near-silence by design
    (acceptable, but it reads as dumb — keep it quiet, don't pretend otherwise);
    no-persona sessions have a nameless prompt; roster `(AI)` suffix presence
    unconfirmed; voiceprint scoring would block the drain if enabled.

## Design principles

1. **One identity.** A single canonical name set per session — session name,
   persona display name, owner name, wake words — matched with one normalizer
   (casefold + strip non-alphanumerics) on every path: roster, judge prompt,
   deterministic gates, moments, STT bias, ingestion coreference. Roster defaults
   to the display name; divergence is validated loudly, never silently accepted.
2. **Deterministic addressing disposes; the model advises.** A confident exact
   address must be able to compel a reply (bounded: not mid-barge, not duplicating
   an in-flight answer). The LLM judge keeps its role for genuinely ambiguous
   turns, but `stay_silent` on a deterministically-addressed turn is reviewable,
   not final.
3. **Self-knowledge is proposed as a basis, for the #389 decision.** The
   recommended position: identity, capability, and session-meta answers cite the
   session/profile, not meeting evidence, while the gate keeps full strength for
   factual assertions, numbers, and third-party claims. Merging this note does
   not decide #389; C-4 implements whatever #389 fixes.
4. **The fallback is a last resort with a memory.** It varies, names what is
   missing, never repeats consecutively, and every blocked sentence is journaled
   for review. If the fallback fires twice in a row, that is itself a fault to
   count, not a steady state.
5. **Judge work is budgeted.** Interim prefetches are throttled, cancellable, and
   never head-of-line-block a final judgement. Provider confidence gates
   low-confidence finals before they reach the judge.
6. **Measure conduct, not just latency.** New per-session counters: addressed
   turns vs replies, verbatim fallback repeats, invalidated sidecars, judge calls
   per final. A conduct report rides with every Live session report.

## Explicitly not changing

Memory, debrief, register, lineage, and the decision intelligence view (validated
in DI-3); the publication contract (#205) and its activation issues (#225, #226);
provider choice (orthogonal — both providers showed the same conduct bugs);
the web UI beyond what the slices need; proactive ambition (stays quota-gated).

## Acceptance criteria (all must hold in a live Meet, not just in tests)

- Zero unexplained silents on exact-name addressing across a full session
  (deterministic + judge paths), counted over finals and excluding correct
  holds mid-barge or on an in-flight duplicate answer; verified against journal
  `policy_decided`.
- Zero verbatim fallback repeats within a meeting; every fallback names what is
  missing; every blocked sentence appears in the journal.
- Identity questions answered from self-knowledge; session-meta answered from
  session state; no evidence quotes demanded where none can exist.
- Judge calls per final bounded (target: p95 ≤ 2); no final judgement older than
  its own turn's deadline because of queueing; superseded prefetches cancelled.
- Turn-end→first-audio p50/p95 reported per session against
  `session_targets.json` (targets, not guarantees) with the provider, model, and
  judge/reply/synthesis split that produced it; regressions versus the session's
  own baseline open follow-ups instead of passing silently.
- The twin's roster name, self-introduction, and the names it answers to are
  provably the same set in a pre-join check.

## Steps (one PR each, after this note is approved)

### C-1. One identity, heard everywhere
Alias set = session name + persona display name + owner name + wake words,
normalized once, used by roster default, judge prompt, deterministic gates,
moments, STT bias, and live-transcript speaker attribution (not Graphiti memory
ingestion, which stays out of scope). Validation rejects silent divergence.
Closes [#387](https://github.com/maskentir/fakeyou/issues/387): addressing by any
of its own names gets a reply, provable in the journal.

### C-2. Fallback with a memory
Varying, specific fallback that never repeats consecutively, with every blocked
sentence journaled for review. No gate semantics change here: which acts may
pass without citations is the #389 decision, implemented in C-4.
Closes [#388](https://github.com/maskentir/fakeyou/issues/388).

### C-3. Judge economy + input correctness
Turn reset on transcript-finals, provider-confidence plumbing with a low-confidence
final gate, prefetch throttle + cancellation, serial-lane relief for finals, and
Principle 2's bounded deterministic override: a confident vocative address the judge
still silences becomes reviewable here (findings 5–6), once C-1's unified identity
makes "addressed" trustworthy. C-3 also lists owner names in the judge payload and
explains them (finding 7); that changes the recorded judge shape, so it lands here
with the simulator cassette re-record instead of in C-1.
Re-measures the interim→final metric honestly. Runs the recorded-transcript
judge comparison for both providers and files the verdict on
[#390](https://github.com/maskentir/fakeyou/issues/390); C-3 is done only when that
eval is filed.

### C-4. Gate taxonomy (needs the #389 decision first)
Implements whatever the [#389](https://github.com/maskentir/fakeyou/issues/389)
decision fixes: which acts pass without citations, per-kind fallback, journaling.
No code here until #389 is decided — the note for C-4 is written after.

### C-5. Live validation + conduct report
Next real meeting: full conduct ledger (addressed-vs-replied, repeats, judge
calls/final, latency split, sidecar/availability counts) filed as the Live
session report. The slice is accepted only when every acceptance bullet above
holds; surprises become follow-up issues.

## Approval requested

Merging this note approves: the one-identity rule with a shared normalizer; the
deterministic-override principle for confident exact addressing (bounded as in
Principle 2); the non-repeating, journaled fallback; judge work budgeting; and
the slice order C-1 → C-2 → C-3, then C-4 after #389 is decided, then C-5. It
does not decide #389; Principle 3 records the recommended position for that
decision.
Anything beyond conduct — memory, publication, providers, proactive autonomy —
needs its own issue and decision.

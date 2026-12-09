# Speech gate taxonomy: what may pass without citations

**Status: proposed for owner approval.** Merging this note approves the taxonomy
and the implementation direction below. It implements nothing. C-4 (gate
taxonomy) starts only after this merges.

## Why this exists

The speech gate (`src/fakeyou/session/speech.py`) blocks any non-meta claim
whose basis is `none` as `unbased_claim`, and the planner then speaks the
fallback. That rule prevents hallucinated facts, but conversational
scaffolding, identity answers, and session-meta answers have no citable
meeting evidence by design, so the gate as written makes legitimate parts of
conversation unsayable — the twin fell back on "what's your name" and "why did
you respond late" in `di3-live-4`. Loosening the gate without a decision risks
re-enabling the hallucinations it exists to prevent. This note fixes the
taxonomy before anyone touches the gate.

## Evidence, including an inconvenient correction

Live journals from the conduct sessions, re-read for this note:

- `di3-live-4`: 8 spoken fallbacks in 11 twin turns. Journaled `speech_rejected`
  rows: 6× `unparsed_plan` (no claim survives a streaming parse failure; the
  first block sticks for the turn) and 2× `basis_mismatch` (`act=fact`,
  `basis=owner_model`, empty refs). **Zero** `unbased_claim` rows.
- `di3-live-3`: 0 `speech_rejected` rows, 0 fallbacks.

So the taxonomy rule was not the proximate cause of the `di3-live-4`
fallbacks: streaming parse fragility and basis/citation mismatches were.
A taxonomy change alone would not have fixed those turns, and this note does
not claim otherwise. What the taxonomy still decides is the well-formed case:
when the model *does* produce a parseable identity/meta answer, today's gate
only lets it through if the model labels it `act=meta, basis=none` with no
refs and no numbers (`check_claim`/`check_sentence`). Identity answers the
model labels `fact` with any basis other than a cited source die as
`basis_mismatch`/`unbased_claim`. Since C-2 (#395), every blocked sentence is
journaled (claim header + sentence hash), so the per-kind blocked rates this
decision needs are measurable from C-5 onward instead of inferred.

## Current mechanics (main @9bd1e39e)

- Acts: `fact`, `opinion`, `proposal`, `question`, `meta`. Bases:
  `owner_model`, `memory`, `brief`, `meeting_live`, `screen`, `inference`,
  `none` (`session/speech.py`).
- `meta` with refs, or a meta sentence containing numbers, is blocked
  (`meta_with_content`). Non-meta with `basis=none` is `unbased_claim`.
  Opinion/proposal need an owner stance; questions need a brief/owner ground;
  numbers must appear in the cited entries or the heard text; internal
  instruction shingles must not leak.
- Session-state questions (attendance, presenter, screen title, own actions)
  already bypass the model reply path via the deterministic state-speech
  renderer. Identity and session-meta *conversation* ("what is your name",
  "why were you slow", "how do I call you") do not have that path.

## Decision options

**A. Keep the gate as-is.** Close #389 with no taxonomy change; fix only the
proximate causes (streaming parse robustness, basis/citation guidance in the
reply prompt). Identity answers remain possible only via well-formed
`meta/none` claims. Cost: the model must reliably choose `meta` for identity
talk; when it chooses `fact` (as in both `di3-live-4` mismatches) the turn
still falls back.

**B. Act-based allowance.** Also pass `basis=none` claims when the sentence
satisfies the existing meta constraints (no refs, no numbers, twin voice, no
instruction disclosure) regardless of act. Cheaper to implement, but the
gate then trusts the model's act label: a qualitative factual assertion
("the launch is going well") labeled `fact/none` in twin voice would pass
with no source at all. That is a real hallucination hole, sized by how often
the model mislabels.

**C. Self-knowledge basis (recommended).** Add a `self` basis whose citations
are session/profile entries the system itself puts in the fact book: twin
identity (display name, roster name, owner name), capability bounds, and
session state the journal can support without inventing numbers (for
example that the twin is present and listening, and qualitative session
meta). Identity/session-meta answers cite those entries like any other
sourced claim: numbers still need a cited entry that contains them, voices
still constrain who may say what, and factual assertions about the meeting
world still need meeting evidence. The publication contract (#205) is
untouched; this basis is for conversational speech only.

## Proposed taxonomy (if C is approved)

| Kind | Examples | Citations |
| --- | --- | --- |
| Scaffolding | greetings, acknowledgements, requests to repeat/clarify | none needed |
| Self-knowledge | name, who the twin is, capabilities, how to address it | `self` entries |
| Session-meta | why the twin was silent/slow, current session mechanics | `self` entries from journal state; no invented numbers |
| Factual assertions, numbers, third-party claims | dates, prices, who said/decided what | mandatory citations, unchanged |
| Owner views | opinions/proposals on the owner's behalf | owner-model stance, unchanged; commitments still blocked |

Per-kind fallback behaviour stays as C-2 shipped it: a blocked turn speaks a
rotating, verdict-specific fallback and journals the blocked sentence hash.

## Acceptance criteria for the C-4 implementation

From #389, unchanged: deterministic tests pin each kind (scaffolding/
identity/meta examples pass without meeting-evidence citations; factual
examples without citations are blocked; blocked content is journaled), and a
live session report shows zero verbatim fallback repeats and no hallucinated
factual claim in the sampled turns. Before C-5, the parse-robustness and
basis-mismatch causes from `di3-live-4` need their own measured follow-up —
they are not silently absorbed into this taxonomy decision.

## Explicitly not authorized

No weakening of the publication-claim path (#205); no prompt change that
encourages uncited factual claims; no provider spend beyond the approved
offline/recorded evaluations. Option B is recorded for completeness; if the
owner prefers B over C, the note should say so explicitly, because B's
hallucination hole is a product risk decision, not an implementation detail.

## Approval requested

Merging this note approves: the taxonomy table above, direction C
(self-knowledge basis from session/profile entries) over A/B, and C-4
starting only after this merge. Anything beyond conversational speech —
memory, publication, providers, proactive autonomy — is out of scope.

# Participation authority levels: what the twin may do unprompted

**Status: proposed for owner approval.** Merging this note approves the level
model, defaults, and migration rule below. It implements nothing. The
implementation lands as its own slice after this merges.

## Why this exists

The twin's speaking authority is emergent, not modeled: it answers when
addressed (judge + participant policy), it may interject proactively when the
deployment's attention settings enable kernel moments plus critic-verified
contributions, and nothing in a join profile says which of those a given twin
is allowed to do. "Controlled participation" is a README ambition lane
promoted to a work item in #383, and it must be decided before autonomy
grows, not after. Today there is also no journal field recording which
authority permitted a given utterance, so a session report cannot answer
"was that authorized, and by what?"

## Current mechanics (main @fa218497)

- `participant_policy_enabled` (join config, default on): in policy mode the
  deterministic addressed signal is vocative-only and the `others_speaking`
  signal counts toward the floor hold; with policy off, addressing is
  mention-based and the others-speaking signal is ignored. Judge-error
  fallback is vocative-based regardless of the flag, and rules admission
  persists policy-off via addressing names. It gates *how* addressed turns
  are recognized, not whether the twin may speak unprompted.
- Attention/proactive lane, two independent gates: kernel moments are bound
  at join only when attention is enabled **and** `transcript_moments` is on;
  the contributor agent exists whenever attention is enabled. Either way,
  proactive claims must pass the speech gate and an independent critic,
  inside existing rate limits (interjections per 10 minutes) and TTL.
  Enablement is per deployment (`settings.perception.attention`, copied into
  the session config at join) — there is no per-twin choice. Replay configs
  never set attention, so replay is always no-proactive today regardless of
  the original live session.
- Hard boundaries that already exist at every level: the twin never approves,
  commits, or agrees on the owner's behalf (the `owner_commitment` gate —
  note it keys off the model's own `commits_owner` flag, so it is a
  declaration check, not a semantic detector); owner views require an
  owner-model or brief stance entry (plus the memory `owner_spoken` voice
  exception); proactive contributions require a sourced basis; publication
  claims stay under contract #205.
- Journal rows: `policy_decided` (reactive lane, pre-planning) records
  decision/reason/confidence but no authority level; proactive/chat turns
  bypass that node, and their permitting basis (claim headers) is recorded
  later at `contribution_verified` / `critic_decided`. No authority field
  exists anywhere today.

## Proposed levels (per-twin join-profile setting)

A new optional field `participation_level` on the join profile and the
session config. When unset, the effective level derives from the session
config's existing attention switch so today's behavior is preserved:
attention enabled → `contributor`, disabled → `addressed` (the settings
default is enabled, so default deployments derive `contributor`). The level
is a ceiling, not a replacement switch: effective proactive speech still
requires the existing attention gates conjunctively — moments binding needs
level ≥ `contributor` **and** attention enabled **and** `transcript_moments`,
contributor presence needs level ≥ `contributor` **and** attention enabled — and an explicit
`addressed` level disables both proactive sites (moments binding and
contributor), because the regular agent would otherwise still speak
proactively through the gated path. When set, the level wins over the
derived default; rate limits and critic thresholds still come from the
existing attention settings.

| Level | May do | May never do |
| --- | --- | --- |
| `observer` | Listen and record. Suppresses all twin voice output: spoken replies, deterministic state answers, the initial-speech greeting, thinking cues/openers, chat replies, and meet actions — cut in before planning/actions, at ingress. Session lifecycle (join/leave/stop) is session control, not twin speech, and is unaffected. | Speak or act in the meeting at all |
| `addressed` | Answer when addressed: judge/policy reply path, deterministic state answers, identity/session-meta on the self basis. | Interject proactively (both proactive sites above are off) |
| `contributor` | `addressed` plus proactive interjections that cite evidence (screen, brief, memory, owner-model facts), inside existing rate limits, TTL, and critic verification. | State owner views proactively (below); approve/commit anything |
| `owner-voice` | `contributor` plus proactively stating pre-approved owner-model positions/preferences/decision rules the owner approved in advance (leaning items hedged as leaning). | Approve, commit, promise, or agree on the owner's behalf — the existing `owner_commitment` gate still blocks the turn |

Participant policy (vocative addressing, others-speaking floor) applies
unchanged at `addressed` and above. The level is fixed at join from the
profile: it can be lowered for a later session by changing the profile,
never raised mid-session.

### Contributor vs owner-voice enforcement

Today the same gated proactive path can already emit owner-view
(opinion/proposal over stance entries) claims, because sourced-basis and
critic checks pass them. The boundary therefore needs an explicit mechanism,
named here so the implementation cannot drift: a deterministic level filter
at the plan gate. Proactive claims at `contributor` whose act is
opinion/proposal (speaking as the owner) are blocked as out-of-scope for
the level; the same claims pass at `owner-voice`. Factual claims citing
stance-kind entries as evidence in twin/reporting voice are not owner views
and remain allowed at `contributor`; the same claim in owner-proxy voice is
an owner view and is blocked below `owner-voice`. Reactive (addressed) owner
views are unaffected at every level above `observer`.

### Escalation and kill-switch

Escalation is dropping and recording, never speaking over: an out-of-scope
attempt at the session's level — proactive at `addressed`, owner-view at
`contributor`, anything spoken at `observer` — is blocked before generation
or at the plan gate, journaled as `blocked_by_level`, and the turn ends
silent (fallback decline lines are speech, so they are themselves
suppressed at `observer` and do not fire for level-blocked proactive cuts).
The kill-switches are the existing ones, named explicitly: the stop intent
and barge-in yield (moot at `observer`, where the twin never holds the
floor), the others-speaking floor hold, and `observer` itself as the
standing profile-level switch. There is no mid-session raise path.

## Audit and reporting

Authority is recorded where the permitting happens, per lane: reactive
`policy_decided` rows gain `authority_level`; proactive utterances carry
`authority_level` plus their permitting basis (claim headers) on
`contribution_verified` / `critic_decided`, and chat utterances carry it on
`reply_plan_observed` / `chat_reply_finished` (ordinary chat replies emit
neither verified nor critic rows); level blocks journal
`blocked_by_level` rows at the gating site. The session report counts
spoken turns by authority path (addressed / proactive-cited / owner-voice /
blocked-by-level) across both event families, so a C-5 report at a
non-default level can show zero out-of-scope utterances from the journal
alone. `authority_level` records the session ceiling, not the per-turn
path; the path remains distinguishable via decision source/reason and the
lane events above. The implementation test that fails when the field is absent must target
`contribution_verified` for the proactive lane, not only `policy_decided`.

## Acceptance criteria for the implementation

From #383, unchanged: deterministic policy tests per level on scripted turns
including barge-in, stop commands (at `observer`, the expectation is that
the stop lexicon never fires because the floor is never held, and no barge
events are journaled), and an attempted out-of-scope statement proving the
twin stays silent or escalates (blocked + journaled) instead of speaking; a
test that fails when the authority field is absent from judged/proactive
decisions at their recording sites above; a live session report at a
non-default level with zero out-of-scope utterances. Migration pin: session
configs predating the field derive the same effective behavior as today
(attention-derived level, both proactive sites), covered by config/snapshot
unit tests — explicitly not by replay parity, since replay configs never
exercised the proactive lane. The field lands in `SessionConfig`, the join
profile schemas (`SessionCreate`/`SessionSnapshot`/`JoinRequest`, by the
`participant_policy_enabled` precedent, so snapshot-based resume preserves an
explicit level), consumer resume re-derivation, and the replay harness's
recorded-behavior mapping; persisted session snapshots predate it and load
tolerantly (digest is not recomputed on load), so no snapshot migration is
required.

## Explicitly not authorized

No approval, commitment, or agreement spoken on the owner's behalf at any
level; no proactive speech about shared-screen claims beyond the existing
publication contract (#205, #225/#226 untouched); no widening of who may
trigger the twin beyond the participant policy; no mid-session escalation.

## Approval requested

Merging this note approves the level model above, the derived-default
migration rule (unset → attention-derived, preserving today's behavior at
both proactive sites), and the per-lane audit fields. If the owner prefers a
different default (for example `addressed` for everyone until a profile opts
up), that choice should be recorded on the PR discussion before merge,
because it changes behavior for deployments that run with attention enabled
today.

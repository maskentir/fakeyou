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

- `participant_policy_enabled` (join snapshot, default on): vocative-only
  addressing for the deterministic gate plus the `others_speaking` floor
  hold. It gates *how* addressed turns are recognized, not whether the twin
  may speak unprompted.
- Attention/proactive lane: kernel moments plus a contributor agent whose
  claims must pass the speech gate and an independent critic, rate-limited
  (`max_interjections_per_10min`), TTL-bound, and enabled per deployment via
  `settings.perception.attention.enabled` (copied into the session snapshot
  at join). There is no per-twin choice.
- Hard boundaries that already exist at every level: the twin never approves,
  commits, or agrees on the owner's behalf (`owner_commitment` gate), owner
  views require owner-model positions, proactive contributions require a
  sourced basis, and publication claims stay under contract #205.
- `policy_decided` journal rows record the decision, reason, and confidence,
  but no authority level or permitting basis.

## Proposed levels (per-twin join-profile setting)

A new optional join-profile/snapshot field `participation_level`. When unset,
the effective level derives from the snapshot's existing attention switch so
today's behavior is preserved bit-for-bit: attention enabled → `contributor`,
disabled → `addressed`. When set, the level wins; attention rate limits and
critic thresholds still come from the existing attention settings.

| Level | May do | May never do |
| --- | --- | --- |
| `observer` | Listen and record. No spoken replies, including addressed turns and state questions. | Speak at all |
| `addressed` (default when derived) | Answer when addressed: judge/policy reply path, deterministic state answers, identity/session-meta on the self basis. | Interject proactively |
| `contributor` | `addressed` plus proactive interjections that cite evidence (screen, brief, memory, owner-model sourced claims), inside existing rate limits, TTL, and critic verification. | State owner views proactively beyond what a cited item supports; approve/commit anything |
| `owner-voice` | `contributor` plus proactively stating pre-approved owner-model positions/preferences/decision rules the owner approved in advance (leaning items hedged as leaning). | Approve, commit, promise, or agree on the owner's behalf — the existing `owner_commitment` gate still blocks the turn |

Participant policy (vocative addressing, others-speaking floor) applies
unchanged at `addressed` and above. `observer` short-circuits before reply
generation entirely; the existing stop/shorter/louder intent handling is
turned off there too, because there is no speech to stop. The level is fixed
at join from the profile: it can be lowered for a later session by changing
the profile, never raised mid-session.

## Audit and reporting

Every `policy_decided` row gains `authority_level` (the effective level for
that session) and, for proactive or owner-voice utterances, the permitting
basis (the cited refs already journaled with the claim headers). The session
report counts spoken turns by level path (addressed / proactive-cited /
owner-voice / blocked-by-level), so a C-5 report at a non-default level can
show zero out-of-scope utterances from the journal alone.

## Acceptance criteria for the implementation

From #383, unchanged: deterministic policy tests per level on scripted turns
including barge-in, stop commands, and an attempted out-of-scope statement
proving the twin stays silent or escalates instead of speaking; a test that
fails when the authority field is absent from judged/proactive decisions; a
live session report at a non-default level with zero out-of-scope utterances.
Migration pin: sessions whose snapshots predate the field replay to the same
effective behavior as today (attention-derived level), covered by snapshot/
replay tests before the field becomes required anywhere.

## Explicitly not authorized

No approval, commitment, or agreement spoken on the owner's behalf at any
level; no proactive speech about shared-screen claims beyond the existing
publication contract (#205, #225/#226 untouched); no widening of who may
trigger the twin beyond the participant policy; no mid-session escalation.

## Approval requested

Merging this note approves the level model above, the derived-default
migration rule (unset → attention-derived, preserving today's behavior), and
the audit fields. If the owner prefers a different default (for example
`addressed` for everyone until a profile opts up), that choice should be
recorded on the PR discussion before merge, because it changes behavior for
deployments that run with attention enabled today.

# FakeYou V2 — Voice Engine Blueprint

Status: proposal for founder approval. No product code changes in this
document. Baseline: `main` at `e997e60` (post #432), measured with the
live journals of sessions `live-415-measure{,-3,-5,-8,-10,-12}` and
source audits on 2026-12-11.

## 0. Decision summary

FakeYou today is a mature AI *meeting* bot whose conversation core is
organized around a meeting session lifecycle. The proposal: invert the
dependency. Build a transport-independent real-time voice engine first
(audio frames, perception, turn-taking, conversation state, speech
generation, interruption, playback reconciliation); Google Meet becomes
one transport adapter among several; the existing meeting intelligence
(memory graph, evidence/gate system, decision lineage, debrief/brief)
is re-hosted on top of the engine as the first application.

Decisions requested from the founder are collected in §8. Everything
else in this document is the engineering recommendation.

Freeze proposal: no new meeting-intelligence features (debrief, brief,
decisions, lineage surfaces) until engine Phase 03 lands. The lane that
stays open is correctness/safety: gate bugs, data-loss bugs, security,
and simulator determinism. The current system remains the production
baseline throughout (stranglerfig, §7).

## 1. Phase 00 — Architecture archaeology (measured)

### 1.1 Size and shape

| Module | Lines | Note |
| --- | ---: | --- |
| `conversation/turn_graph.py` | 2,298 | participation, evidence, speech, commands, cancellation, recovery in one graph |
| `conversation/actor.py` | 1,719 | ingress, early commit, barge-in, floor, lifecycle |
| `conversation/conversation.py` | 1,065 | responder, planner pump, gate trace |
| `orchestration/join.py` | 772 | session assembly |
| `conversation/reply_planner.py` | 579 | sentence planning + speech gate |
| `conversation/turn_judge.py` | 515 | window + judge cache |
| `orchestration/turn_feed.py` | 182 | lanes + early-commit entry |
| **Total `src/`** | **68,564** | conversation 9,445 · orchestration 6,408 · api 5,271 · debrief 4,932 · audio 4,909 · meet 3,200 |

### 1.2 Coupling map (better than expected)

- `conversation/` imports neither `orchestration/` nor `meet/`
  (verified by grep). Dependencies point inward already: the
  conversation core consumes `TranscriptEvent`s and ports
  (`Responder`, `TurnJudging`, `StateSpeech`, …) wired in
  `orchestration/assembly.py`.
- Provider abstraction already exists and is used:
  `transcription/contract.py` (SpeechSinks; Deepgram + Muse
  implementations), `speech/contract.py` + `registry.py`
  (Cartesia/ElevenLabs/MiniMax/OpenAI TTS).
- `meet/` (3,200 lines) is isolated browser automation
  (join, actions, watchdog, participant observer).
- The coupling that hurts is **lifecycle**, not imports:
  `worker-sessions` owns browser, PulseAudio graph, STT socket,
  conversation actor, and TTS playback in one meeting worker
  (`orchestration/join.py` assembly). Nothing can run the conversation
  core without a meeting-shaped session around it. There is no
  transport-neutral session object to reuse for WebRTC/WebSocket.

### 1.3 Concurrency: zero backpressure anywhere

Every queue in `src/` is `asyncio.Queue()` unbounded (11 sites,
`maxsize` appears nowhere):

| Site | Queue | Current risk |
| --- | --- | --- |
| `orchestration/turn_feed.py:35` | lane work | unbounded turn backlog during long generations |
| `conversation/turn_graph.py:1934` | prepared speech | unbounded prepared sentences |
| `audio/graph.py:31` | PCM frames (`PcmQueue.put_nowait`) | audio accumulates unbounded when STT lags |
| `audio/playback.py:250,408` | synth chunks / clips | unbounded playback backlog after interruption |
| `speech/websocket.py:91,240` | TTS outbox / chunks | unbounded under slow consumer |
| `worker/consumer.py:368` | live queue | unbounded session events |
| `worker/status_writer.py:39` | phase updates | low risk, still unbounded |

No drop policy, no coalescing policy, no cancellation propagation
contract between lanes. Interruption today works via generation
counters and playback receipts (actor `PlaybackReceipt`, floor
generations) — real assets, but queueing discipline is absent.

### 1.4 Latency decomposition (session `live-415-measure-12`, post Phase 1b)

Per-leg medians from the journal (n=11 turns):

| Leg | Median | Note |
| --- | ---: | --- |
| Final transcript → policy decided | 2.259 s | ≈ judge latency (median model call 2.195 s, n=39) |
| Reply generation (TTFT→complete) | 1.878 s | overlapped when draft adopted |
| Policy → synthesis started | 0.128 s | cue/take overhead, small |
| Synthesis started → first PCM | 0.155 s | TTS first-audio is already fast |
| **final→first audio, adopted turns** | **~2.3–2.6 s** | p50 overall 2.32 s (n=10) |
| **final→first audio, fresh turns** | **~4.4 s** | judge + generation serial |

Conclusions:

1. The turn judge is an LLM call serially gating **every** turn
   (median 2.2 s). No transport or TTS optimization reaches sub-second
   while it stays serial. This is the single largest lever in the
   system — larger than STT/TTS choice.
2. Interim/speculative generation already proved it can hide the
   generation leg (adoption live since #429, ~50% of turns after
   #431 guards). The judge leg is now the wall.
3. Evidence turns are a separate class: `evidence_then_speech` turns
   pay judge + evidence gathering + generation serially today
   (worst turn 5.4 s). They need their own budget, not the simple-turn
   budget.

### 1.5 Assets worth keeping as-is

- Speech gate taxonomy + FactBook/evidence system (`session/speech.py`,
  `conversation/speech_book.py`) — the correctness moat; no reference
  framework has anything comparable.
- Reply planner claim retention + playback accounting/receipts
  (the reconciliation primitive a full-duplex engine needs).
- Draft/bridge machinery (#425–#431): speculative generation,
  slot ownership, prefix adoption with revalidation.
- Deterministic simulator (cassettes + per-turn journal oracle) —
  the evaluation asset most voice frameworks lack. Hardened in #432.
- Memory graph (Graphiti/Neo4j), decision lineage, owner model.

## 2. Reference architectures (verified against current docs)

### Pipecat (Python, open source)

Frame-processor pipelines: processors connected by typed frames
(`OutputAudioRawFrame`, `InterruptionFrame`, …), transports at both
ends (Daily/WebRTC/local), observers for turn tracking. The
`UserTurnProcessor` separates **inference triggered** (enough signal
to start thinking) from **turn stopped** (semantically final) via
pluggable stop strategies — the exact split our speculative trigger
needs, generalized. Interruption is a first-class frame that cancels
in-progress output pipeline-wide. Lesson to adopt: frame contracts +
turn-strategy pluggability + interruption as a typed pipeline citizen,
not ad-hoc flags.

### LiveKit Agents (Python, open source)

`AgentSession` with `TurnHandlingOptions`: turn detection strategies
(`stt` / `vad` / `realtime_llm` / `manual` / custom detector),
endpointing (fixed/dynamic EMA), interruption (adaptive ML vs VAD),
and **preemptive generation** (start LLM on the preflight transcript
before turn confirmation). Lesson: turn handling as session-level
configuration with strategy objects; preemptive generation as a
supported, named mode (validates our draft direction); adaptive
interruption distinguishing backchannel from real interruption.

### Deepgram Flux (provider) — verified limitation

Flux emits model-native turn events (`StartOfTurn`, `Update`,
`EagerEndOfTurn`, `TurnResumed`, `EndOfTurn`) with configurable
`eot_threshold` / `eager_eot_threshold` / `eot_timeout_ms`.
**Verified 2026-12-11 against Deepgram docs: `flux-general-en` is
English-only; `flux-general-multi` covers 10 languages (en, es, fr,
de, hi, ru, pt, ja, it, nl) — Indonesian (`id`) is not supported.**
Nova-3 does support `id` (already our live STT). Consequence: Flux
native EOT is an English fast-path option only; the Indonesian path
needs our own end-of-turn detector on nova-3 interims (semantic
classifier over interim text + acoustic pause), which is Phase 02
work either way. Cartesia ink-2 exposes the same turn-event shape
(`turn.start/update/eager_end/resume/end`); its language coverage for
`id` is unverified and is a Phase 02 spike question, not an assumption.

### Cartesia Line (platform)

Managed voice-agent platform on Sonic TTS + ink STT with native turn
detection and interruption handling. Useful as design reference for
the eager-end pattern (generate on `eager_end`, cancel on `resume`,
play on `end` — documented verbatim in their STT turns guide), not as
a dependency: self-hosted positioning and our gate/planner depth
argue for owning the engine.

## 3. Target architecture (FakeYou V2)

Dependency direction inverted versus today: applications depend on
the engine; transports plug into the engine; providers plug into
perception/generation ports. The meeting intelligence layer becomes
an application on top, consuming engine events (turns, claims,
playback receipts) instead of owning the session lifecycle.

```
Applications      Meeting Twin · Voice Assistant · Custom Agents
     │  (agent intelligence: reasoning, tools, gate, memory, policy)
Engine ───────────┤
  Conversation    │  turn state machine · floor mgmt · speculative exec
                  │  interruption control · playback reconciliation
  Perception      │  audio frames · VAD · streaming STT (provider ports)
                  │  semantic endpointing · speaker awareness
  Generation      │  streaming synth (provider ports) · prosody-neutral
                  │  chunk scheduling · cancellation
Transports ───────┤  Google Meet (extracted from meet/, adapter #1)
                  │  WebRTC · WebSocket · Native audio · SIP · Replay/Sim
```

### 3.1 Core contracts (new, transport-neutral)

- **AudioFrame**: PCM samples + capture timestamp (monotonic engine
  clock) + source id. All transports produce/consume these; no
  PulseAudio/Chromium types leak past adapters.
- **Perception events**: `SpeechStarted`, `InterimTranscript`
  (cumulative, coalescable), `EagerEndOfTurn`, `EndOfTurn` (final
  transcript), `SpeechStopped`. Provider turn events (Flux/ink-2) map
  onto these; nova-3 path synthesizes Eager/End from interim stream +
  endpoint detector.
- **Turn lifecycle**: `UserTurnStarted → InferenceTriggered →
  UserTurnStopped → AgentSpeaking → Interrupted/Completed`, mirroring
  Pipecat's split. Inference may trigger before stop (speculative);
  speaking may start only after stop + admission (gate unchanged).
- **Interruption**: typed engine event with generation token;
  cancels generation, synthesis, and playback queue atomically;
  conversation history reconciled to *audible* prefix only (playback
  receipts already tracked — extend from sentence to time-accurate
  playout accounting).
- **Bounded lanes with explicit policies** (the §1.3 fix):

  | Lane | Bound | Overflow policy |
  | --- | --- |---|
  | audio frames (in) | 2 s of frames | drop oldest, count drops |
  | interim transcripts | 1 (latest) | coalesce, never queue |
  | final transcripts | 32 turns | block producer (never drop finals) |
  | generation chunks | 8 s of audio | cancel on interruption token |
  | synth outbox | 4 s of audio | drop on interrupt, else block |
  | control/status | 64 | drop oldest status |

- **Two-tier turn decision** (the latency fix): fast path decides
  locally (addressed + confidence from endpoint/VAD/lexical signals,
  target <100 ms) for simple turns; the LLM judge becomes an async
  verifier/advisor for ambiguous turns and the authority for
  policy-bearing turns (evidence, owner-proxy, commands). The speech
  gate remains the speaking authority in all paths — speculative
  generation may start on the fast path, speech may start only after
  gate admission. Safety is preserved because admission ≠ trigger.

### 3.2 What happens to today's modules

| Current | V2 home | Action |
| --- | --- | --- |
| `conversation/turn_graph.py` (2,298) | engine conversation core | decompose: turn state machine, floor, speculative exec, command execution become separate units (§4 Phase 03) |
| `conversation/actor.py` (1,719) | engine session runtime | split ingress-lanes from floor/playback accounting |
| `conversation/conversation.py` + planner + gate | agent intelligence | keep, re-host behind engine ports |
| `transcription/*`, `speech/*` contracts | perception/generation ports | keep + add Flux/ink-2 adapters |
| `meet/` browser automation | transport adapter #1 | extract behind AudioFrame/WebRTC-shaped port |
| `orchestration/join.py` assembly | composition root | becomes adapter wiring, not lifecycle owner |
| `worker-sessions` | app host | shrinks to running adapters + engine process(es) |
| simulator | engine test transport | becomes the deterministic replay transport (§6) |
| memory/debrief/decisions/lineage | application layer | freeze features; keep consuming engine events |

## 4. Latency budget (simple turns, measured from listener side)

Decomposition targets (p50), derived from §1.4 actuals:

| Leg | Today (median) | V2 target | Mechanism |
| --- | ---: | ---: | --- |
| Endpoint detection (last speech → EndOfTurn) | ~300 ms (nova-3 endpointing) | ≤250 ms | Flux eager EOT (en) / own EOT detector (id) |
| Turn decision | 2,195 ms (serial LLM judge) | ≤100 ms fast path | two-tier decision (§3.1); judge demoted to async verifier |
| LLM first token | ~300–500 ms | ≤350 ms | speculative generation on InferenceTriggered |
| TTS first audio | 155 ms | ≤200 ms | unchanged (already meets) |
| Transport + playout start | ~100 ms (local sink) | ≤150 ms | WebRTC jitter buffer budget |
| **Total simple-turn p50** | **~2,600 ms adopted / 4,400 ms fresh** | **≤800 ms** | sum of legs with overlap |

Evidence/tool turns get a separate budget (p50 ≤3.5 s today-class,
target ≤2.5 s via overlapped evidence gathering during speech) and
are measured separately — conflating them with simple turns is how
the 8.2 s outlier in the November validation happened.

## 5. Phased roadmap (each phase ends at a gate)

- **00 Archaeology** (this document). Gate: founder approval of §7/§8
  decisions.
- **01 Audio foundation.** AudioFrame contracts, engine clock,
  bounded lanes (§3.1 table) retrofitted into the *current* stack
  first (turn_feed lanes, PcmQueue, playback queues) — measurable
  backpressure with zero behavior change. Exit: no unbounded queue
  in `src/` (lint-enforced), simulator green.
- **02 Speech perception.** Provider turn-event adapters (Flux-en,
  ink-2 if `id` verified) + own EOT detector for nova-3/Indonesian
  (semantic classifier on interims; evaluate offline against recorded
  sessions). Eager-end → inference-trigger wiring. Exit: endpoint
  latency distribution measured on recorded audio; id path ≥ nova-3
  baseline accuracy.
- **03 Conversation engine.** Extract turn state machine + floor +
  speculative execution from `turn_graph.py`/`actor.py` behind the
  §3.1 contracts; two-tier decision (fast path + async judge);
  interruption with playback reconciliation. Exit: live Meet session
  on the new engine (Meet adapter) meets §4 simple-turn budget;
  gate verdicts unchanged on replay suites.
- **04 Voice generation.** Streaming synth scheduling, chunk-level
  cancellation, prosody-neutral chunking; TTS provider ports already
  exist. Exit: barge-in-to-silence p95 ≤200 ms in simulator + live.
- **05 Agent intelligence re-host.** Gate/planner/memory/tools behind
  engine ports (largely relocation); decision intelligence resumes
  feature work here.
- **06 Platform.** Session API + SDK + playground on the engine;
  WebRTC transport GA; WebSocket transport for embedded use.
- **07 Production qualification.** Load/multi-party/fault-injection
  suites on the simulator transport; latency budgets as CI gates.
- **08 Engineering Twin.** Meeting intelligence apps rebuilt on the
  engine (the current feature set, re-hosted).

## 6. Evaluation strategy

Keep and extend what already works: cassette replay (deterministic
request/response), per-turn journal oracle, and the hardened
simulator (#432). Add: per-leg latency histograms from journal
timestamps (endpointing / decision / TTFT / TTA / playout) as CI
artifacts; recorded-audio EOT benchmark for Phase 02 (offline
diarization assets already exist); barge-in latency measured in the
simulator's page clock, not wall-clock process time.

## 7. Freeze and migration policy

- **Frozen**: new meeting-intelligence features (debrief/brief/
  decisions/lineage surfaces) until Phase 03 exit.
- **Never frozen**: speech-gate correctness, data-loss/data-corruption
  bugs, security, simulator determinism, live-session measurement.
- **Baseline preservation**: current main remains runnable
  throughout; the engine grows alongside behind transport adapters
  (stranglerfig). Meet adapter is extracted from `meet/` +
  `worker-sessions` without changing Meet behavior.
- **Breaking changes allowed** in engine-internal APIs; **not**
  allowed silently in persisted records/memory formats (migration
  required, as with alembic history so far).

## 8. Decision record

Approved by the founder 2026-12-11:

- Transport order: Meet adapter first (extract from `meet/` +
  `worker-sessions` in Phases 01–03), WebRTC in Phase 06.
- Pipecat: concepts only for Phases 01–04; dependency decision
  revisited with profiling data at Phase 05.
- Freeze: limited freeze per §7 (new meeting-intelligence features
  frozen until Phase 03 exit; correctness lane stays open).

Still open (Phase 03 gate, not blocking Phase 01): judge-demotion
safety sign-off (§3.1 two-tier decision) and Indonesian EOT detector
approach (§8.3 of the draft list below, now resolved as: own detector
on nova-3 — Flux verified `id`-unsupported 2026-12-11).

## 9. Open decisions for the founder

1. **Transport order**: extract Meet adapter first (de-risks the
   incumbent product), or build WebRTC-native first (greenfield
   engine validation)? Recommendation: Meet adapter extraction in
   Phase 01–03 (proves engine under real conditions), WebRTC in
   Phase 06.
2. **Adopt Pipecat as a dependency vs concepts-only**: adoption
   buys transports/turn machinery but fights our gate/planner
   integration and Python-level frame overhead is unmeasured.
   Recommendation: concepts-only for Phases 01–04; revisit with
   profiling data at Phase 05.
3. **Indonesian EOT**: Flux verified English/multilingual-10 without
   `id` (2026-12-11 docs). Recommendation: own EOT detector for
   nova-3 `id` path (Phase 02), Flux only behind provider port for
   English.
4. **Judge demotion safety**: fast-path lexical decision + async LLM
   verification changes the admission model. The speech gate stays
   authoritative for speaking; the change is only about *when
   generation may start* and *which turns need the judge before
   speech*. Needs explicit sign-off because participation errors
   become possible on fast-path false positives (bounded by gate +
   final-judge verification before long answers).

## Appendix — evidence base

- Live journals: `live-415-measure{,-3,-5,-8,-10,-12}` (adoption
  arc #425→#431, latency legs §1.4 from session 12).
- Simulator determinism work: #432 (cumulative voice measurement,
  accumulated-silence segmenter, alternate-path closure).
- External docs fetched 2026-12-11: Pipecat (Context7
  `/pipecat-ai/pipecat`), LiveKit Agents (Context7 `/livekit/agents`),
  Deepgram Flux (Context7 starters + developers.deepgram.com/docs/flux
  and `/docs/models-languages-overview`), Cartesia (Context7
  `/websites/cartesia_ai`, STT turns guide).

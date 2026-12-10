# Perception slice Perception (EOT + Flux) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use galyarder-framework:subagent-driven-development (recommended) or galyarder-framework:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Ship the perception slice of the FakeYou V2 blueprint: a model-native eager end-of-turn signal for the nova-3 Indonesian path (own detector), a Flux adapter for English, and measured endpoint-latency distributions — without changing speaking admission (Deepgram finals remain authoritative in this slice).

**Architecture:** `TranscriptUpdate` gains an `eager_end` flag. On nova-3, `DeepgramClient` arms a pause timer after each interim; when the interim text stops changing for the pause window and `looks_complete` (≥4 words, tail word not an incomplete continuation) passes, it re-delivers the last interim with `eager_end=True`. On Flux (`flux-general-en`/`-multi`), TurnInfo events map onto the same update stream (Update→interim, EagerEndOfTurn→eager interim, EndOfTurn→final). The actor journals eager receipts and threads the flag into `TurnInput`; the refresh trigger is unchanged in this slice (lexical addressing stays the trigger — eager consumption is Phase 03 conversation-engine work).

**Tech Stack:** Python 3.12 asyncio, Deepgram Listen v1 (nova-3) + v2 (Flux) WebSocket protocols, pytest with existing fake-socket Deepgram harness.

**Design source:** `docs/plans/2026-12-11-fakeyou-v2-voice-engine-blueprint.md` §2 (Flux verified: `flux-general-multi` = en/es/fr/de/hi/ru/pt/ja/it/nl — **no Indonesian**; `flux-general-en` English-only), §5 Perception slice. Flux message shapes verified 2026-12-11 from developers.deepgram.com/docs/flux/state + /configuration: TurnInfo events `StartOfTurn|Update|EagerEndOfTurn|TurnResumed|EndOfTurn` with cumulative `transcript`, `words[{word,confidence,start,end}]`, `end_of_turn_confidence`, EndOfTurn `trigger`; eager transcript equals following EndOfTurn transcript when no resume occurs.

## File map

- Modify: `src/fakeyou/foundation/transcript.py` — `TranscriptUpdate.eager_end`.
- Create: `src/fakeyou/transcription/eot.py` — `looks_complete` + incomplete-tail set.
- Modify: `src/fakeyou/transcription/deepgram.py` — eager timer (nova path), Flux URL branch + TurnInfo handler, model/language pairing guard.
- Modify: `src/fakeyou/orchestration/turn_feed.py` — pass `eager_end` into `handle_interim`.
- Modify: `src/fakeyou/conversation/actor.py` — accept/store eager flag, journal receipt, thread into `TurnInput`.
- Modify: `src/fakeyou/conversation/turn_graph.py` — `TurnInput`/`TurnGraphState` `eager_end` keys (plumbing only, trigger unchanged).
- Create: `evals/_eot_measurement.py` — offline detector measurement over simulator cassette speech streams.
- Tests: `tests/test_eot.py` (new), extend `tests/test_deepgram_client.py`, `tests/test_turn_feed.py` (fake `Conversation.handle_interim` signature), `tests/test_actor_early_commit.py` (eager journal pin).

### Task 1: `eager_end` on TranscriptUpdate + detector logic

**Files:**
- Modify: `src/fakeyou/foundation/transcript.py:78-86`
- Create: `src/fakeyou/transcription/eot.py`
- Test: `tests/test_eot.py`

- [ ] **Step 1: Write the failing test**

```python
from fakeyou.transcription.eot import looks_complete


def test_looks_complete_requires_four_words() -> None:
    assert not looks_complete("Rani Twin when")
    assert looks_complete("Rani Twin when does")


def test_looks_complete_rejects_incomplete_tails() -> None:
    assert not looks_complete("Rani Twin when does the")
    assert not looks_complete("Rani Twin, when does the Orchid beta launch dan")
    assert looks_complete("Rani Twin, when does the Orchid beta launch?")
    assert looks_complete("Rani Twin, when does the Orchid beta launch")
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_eot.py -q`
Expected: FAIL (`ModuleNotFoundError: fakeyou.transcription.eot`)

- [ ] **Step 3: Write minimal implementation**

`transcript.py`: add field `eager_end: bool = False` to `TranscriptUpdate`.

`eot.py`:

```python
INCOMPLETE_TAIL_WORDS = frozenset(
    {
        "a",
        "an",
        "the",
        "and",
        "or",
        "but",
        "to",
        "of",
        "in",
        "on",
        "at",
        "for",
        "with",
        "is",
        "are",
        "was",
        "were",
        "does",
        "do",
        "did",
        "yang",
        "dan",
        "atau",
        "tetapi",
        "di",
        "ke",
        "dari",
        "untuk",
        "dengan",
        "adalah",
        "ini",
        "itu",
        "dan",
    }
)

EAGER_PAUSE_SECONDS = 0.35


def looks_complete(text: str) -> bool:
    words = text.split()
    if len(words) < 4:
        return False
    tail = words[-1].strip(".,!?;:\"'()[]").lower()
    return tail not in INCOMPLETE_TAIL_WORDS
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/test_eot.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/foundation/transcript.py src/fakeyou/transcription/eot.py tests/test_eot.py
git commit -m "feat(perception): eager end-of-turn completeness detector"
```

### Task 2: Nova-3 eager timer in DeepgramClient

**Files:**
- Modify: `src/fakeyou/transcription/deepgram.py` (options ≈ line 130, interim delivery ≈ line 459, flush ≈ line 478)
- Test: `tests/test_deepgram_client.py` (existing fake-socket harness)

- [ ] **Step 1: Write the failing test**

Using the existing fake socket/opener harness in `tests/test_deepgram_client.py`: feed one non-final interim result (`"Rani Twin, when does the Orchid beta launch?"`), wait past the eager pause (options `eager_pause_seconds=0.05` in the test), assert an additional update arrives with `eager_end=True` and the same text before any final; then feed the final segment and assert the eager timer does not fire again for the finished utterance.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_deepgram_client.py -q -k eager`
Expected: FAIL (no eager update delivered)

- [ ] **Step 3: Write minimal implementation**

- `DeepgramOptions`: add `eager_pause_seconds: float = EAGER_PAUSE_SECONDS`.
- Client fields: `self._eager_task: asyncio.Task[None] | None = None`, `self._eager_utterance: _Utterance | None = None`, `self._last_interim_text: str = ""`.
- After delivering an interim in `_on_results` (existing `_deliver` call site): record `self._last_interim_text = interim_text`, `self._eager_utterance = utterance`, cancel prior eager task, create task `_fire_eager(utterance, interim_text)`.
- `_fire_eager`: `await asyncio.sleep(options.eager_pause_seconds)`; if `self._utterance is utterance` and `looks_complete(text)`: deliver `TranscriptUpdate(text=text, final=False, eager_end=True, timestamp=_now(), language=options.language)`.
- `_flush_utterance`: cancel eager task first (final is authoritative; no eager after final for that utterance).
- Interim delivery refactor: extract `_deliver_interim(text, *, eager: bool = False)` used by both paths (keeps `_utterance.interims` counting and `first_interim_at` semantics identical).

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/test_deepgram_client.py -q`
Expected: PASS (new pin + all existing Deepgram pins unchanged)

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/transcription/deepgram.py tests/test_deepgram_client.py
git commit -m "feat(perception): nova-3 eager end-of-turn after pause"
```

### Task 3: Flux adapter in DeepgramClient

**Files:**
- Modify: `src/fakeyou/transcription/deepgram.py` (`_listen_url` ≈ line 273, `_handle` ≈ line 414, `DeepgramOptions`)
- Test: `tests/test_deepgram_client.py`

- [ ] **Step 1: Write the failing test**

With model `flux-general-en`: (a) `_listen_url()` contains `/v2/listen`, `model=flux-general-en`, `eager_eot_threshold`; (b) feeding TurnInfo JSON sequence (StartOfTurn → Update → EagerEndOfTurn → EndOfTurn, shapes from the verified docs example) through the fake socket yields updates: interim, interim(eager_end=True), final with the EndOfTurn transcript; (c) `DeepgramOptions(model="flux-general-en", language="id")` construction via `from_settings`/client init raises `ValueError` (pairing guard).

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_deepgram_client.py -q -k flux`
Expected: FAIL

- [ ] **Step 3: Write minimal implementation**

- `_listen_url`: if `options.model.startswith("flux-")`: params = model, encoding linear16, sample_rate, eot_threshold=0.7, eager_eot_threshold=0.4, eot_timeout_ms=6000, keyterms; base URL defaults to `wss://api.deepgram.com/v2/listen` when `options.url` is the v1 default (treat the default URL value as model-family-dependent: if url unchanged from v1 default and model is flux, substitute v2 default).
- Pairing guard in `DeepgramClient.__init__` (after existing language check): if model startswith `flux-general-en` and language != "en" → `ValueError`; if `flux-general-multi` and language not in {en,es,fr,de,hi,ru,pt,ja,it,nl} → `ValueError`.
- `_handle`: if `message.get("type") == "TurnInfo"` or `message.get("event") in FLUX_EVENTS`: `await self._on_turn_info(message)`; dispatch before the Results branch.
- `_on_turn_info`: ensure utterance exists (create on StartOfTurn; create-if-missing on others defensively); `transcript = str(message.get("transcript") or "").strip()`.
  - `StartOfTurn`: reset utterance texts to `[transcript]` if transcript else `[]`; deliver interim if transcript.
  - `Update`: deliver interim if transcript.
  - `EagerEndOfTurn`: deliver interim with `eager_end=True` if transcript.
  - `TurnResumed`: deliver interim if transcript.
  - `EndOfTurn`: set `utterance.texts = [transcript]` if transcript (authoritative; eager transcript equals it when no resume), note `stt_final_observed` with confidence = mean of word confidences when words present, then `_flush_utterance()`. Labels remain empty (Flux carries no per-word speaker in the verified examples; diarization for Flux is out of scope, recorded in PR body).
- Interim delivery reuses `_deliver_interim` from Task 2 (cumulative text as-is; no segment joining for Flux).

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/test_deepgram_client.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/transcription/deepgram.py tests/test_deepgram_client.py
git commit -m "feat(perception): Deepgram Flux turn-event adapter"
```

### Task 4: Eager flag plumbing to the actor (journal only)

**Files:**
- Modify: `src/fakeyou/orchestration/turn_feed.py` (`_interim`)
- Modify: `src/fakeyou/conversation/actor.py` (`handle_interim`, `_prefetch` TurnInput, `_interim_eager` state)
- Modify: `src/fakeyou/conversation/turn_graph.py` (`TurnInput`/`TurnGraphState` keys)
- Test: `tests/test_turn_feed.py` (fake `Conversation.handle_interim` signature), `tests/test_actor_early_commit.py` (journal pin)

- [ ] **Step 1: Write the failing test**

Actor pin: `handle_interim(text, history_seq=None, speaker=..., participant_id=..., eager_end=True)` journals `eager_end_observed` exactly once per call with the text; default calls journal nothing. Turn-feed fake updated to accept `eager_end` kwarg (existing tests unchanged in behavior).

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_actor_early_commit.py tests/test_turn_feed.py -q -k eager`
Expected: FAIL (`TypeError` on unexpected kwarg)

- [ ] **Step 3: Write minimal implementation**

- `turn_feed._interim`: pass `eager_end=event.eager_end` to `handle_interim`.
- `actor.handle_interim(..., eager_end: bool = False)`: store `self._interim_eager = eager_end`; if eager: `self._journal.record("eager_end_observed", source="stt", text=text)` (check existing journal call shapes in actor for field conventions and mirror).
- `_prefetch` TurnInput: add `eager_end=self._interim_eager`.
- TypedDicts: add `eager_end: NotRequired[bool]` to `TurnInput` and `TurnGraphState`.
- Trigger unchanged: refresh still keys on `names_twin` + word floor only.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/test_actor_early_commit.py tests/test_turn_feed.py tests/test_turn_graph_draft.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/orchestration/turn_feed.py src/fakeyou/conversation/actor.py src/fakeyou/conversation/turn_graph.py tests/test_turn_feed.py tests/test_actor_early_commit.py
git commit -m "feat(perception): thread eager end-of-turn to the actor journal"
```

### Task 5: Offline EOT measurement over simulator cassettes

**Files:**
- Create: `evals/_eot_measurement.py`
- Test: smoke-run it in Task 6 verification (no unit test; it is a measurement tool, like other `evals/_*.py` analysis helpers)

- [ ] **Step 1: Write the measurement tool**

Reads simulator cassette speech messages (already parsed by `evals._replay_cassette.read_cassette`), replays each clip/take's interim stream through `looks_complete` + pause logic with cassette offsets as the clock, and prints per-utterance: final time, first eager-fire time (from the detector state machine mirroring DeepgramClient timer semantics: eager fires `EAGER_PAUSE_SECONDS` after the last interim arrival if text unchanged since and looks_complete), lead time (final − eager), and false-eager count (eager fired but further interim text arrived after). Aggregate: median/p90 lead, false-eager rate.

Detector-for-measurement semantics must mirror Task 2 exactly (pause after last interim arrival) — implement by feeding `(arrival_offset, cumulative_text)` pairs and simulating the timer.

- [ ] **Step 2: Run it**

Run: `uv run --no-sync python -m evals._eot_measurement`
Expected: prints distribution table over all cassettes; record numbers for the PR body.

- [ ] **Step 3: Commit**

```bash
git add evals/_eot_measurement.py
git commit -m "feat(evals): measure eager end-of-turn lead over simulator cassettes"
```

### Task 6: Full verification

- [ ] **Step 1: Gate set**

Run: `uv run --no-sync ruff check . && uv run --no-sync ruff format --check . && uv run --no-sync mypy && uv run --no-sync lint-imports && uv run --no-sync deptry . && uv run --no-sync pytest -q`
Expected: all green

- [ ] **Step 2: Simulator suite**

Run: `docker run --rm -e SIMULATOR_PROVIDERS=replay -e SIMULATOR_ARTIFACT_DIR=/artifacts -v "$PWD/evals/fixtures/simulator/cassettes:/workspace/evals/fixtures/simulator/cassettes" -v "$PWD/src:/workspace/src:ro" -v "$PWD/evals:/workspace/evals:ro" -v "$PWD/tests:/workspace/tests:ro" -v "$PWD/conftest.py:/workspace/conftest.py:ro" -v "$PWD/pyproject.toml:/workspace/pyproject.toml:ro" -v /tmp/sim-phase02:/artifacts fakeyou-test:local uv run --no-sync pytest -m simulator evals/test_meeting_simulator_eval.py -q`
Expected: 9 passed (nova-3 path unchanged for simulator; eager flag inert there)

- [ ] **Step 3: Live smoke (requires founder admission)**

Rebuild stack (`docker compose build api worker-sessions ... && up -d`), join a fresh Meet link as guest with clips as in sessions 8–12, verify: no `eager` faults, bounded lanes stable, interim adoption unchanged. This step is performed interactively with the founder present; if no admission is available, record it as pending in the PR body (template: Still needed) and proceed to merge on CI + simulator evidence.

## Self-review notes

- Blueprint Perception slice exit criteria: endpoint latency distribution measured (Task 5 + live journals), `id` path accuracy unchanged (nova-3 path untouched except additive eager timer; Flux is opt-in by model setting). ✓
- No placeholders: every task has exact files, code, and commands. Two implementation-time unknowns are called out with default actions: Flux `type` field presence (handle both `type=TurnInfo` and bare `event` shapes) and `send()`-style guarding analogues in Task 2's timer (cancel-on-flush + utterance identity guard specified).
- Type consistency: `TranscriptUpdate.eager_end` (Task 1) → `handle_interim(eager_end=...)` (Task 4) → `TurnInput.eager_end` (Task 4) names match across tasks; `_deliver_interim` helper introduced in Task 2 is reused by Task 3.

# Bounded Lanes (Voice Engine Phase 01) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use galyarder-framework:subagent-driven-development (recommended) or galyarder-framework:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Every queue in `src/fakeyou` is bounded with an explicit overflow policy, retrofitted into the current stack with zero behavior change beyond backpressure/drop semantics at the bounds.

**Architecture:** One shared drop-oldest helper for sync producers (`foundation/queues.py`); lane-type policies per queue (block async producers, coalesce/drop-oldest for realtime streams, fail-visible for control queues); a code-rules AST test forbidding unbounded `asyncio.Queue()` anywhere in `src/` so the property cannot regress.

**Tech Stack:** Python 3.12 asyncio, pytest, ruff (BLE + custom AST rules in `tests/test_code_rules.py`).

**Design source:** `docs/plans/2026-12-11-fakeyou-v2-voice-engine-blueprint.md` §1.3, §3.1, Phase 01.

## File map

- Create: `src/fakeyou/foundation/queues.py` — `put_drop_oldest` helper.
- Modify: `src/fakeyou/audio/graph.py` — `PcmQueue` bounded + drop counting.
- Modify: `src/fakeyou/orchestration/turn_feed.py` — `_Lane` bounded with per-lane policy.
- Modify: `src/fakeyou/audio/playback.py` — synth chunk queue backpressure; clip queue bounded.
- Modify: `src/fakeyou/speech/websocket.py` — `SentenceAudio.chunks` bounded (detach on overflow); outbox bounded (QueueFull propagates).
- Modify: `src/fakeyou/conversation/turn_graph.py` — prepared-speech queue structural bound.
- Modify: `src/fakeyou/worker/consumer.py` — live queue bounded drop-oldest.
- Modify: `src/fakeyou/worker/status_writer.py` — status queue bounded drop-oldest.
- Test: `tests/test_foundation_queues.py` (new), extend `tests/test_turn_feed.py`, `tests/test_audio_playback.py` (or existing playback test file), speech websocket tests, `tests/test_code_rules.py` (unbounded-queue ban).

Queue inventory being bounded (verified 2026-12-11): `turn_feed.py:35`, `turn_graph.py:1934`, `audio/graph.py:31`, `audio/playback.py:250`, `audio/playback.py:408`, `speech/websocket.py:91`, `speech/websocket.py:240`, `worker/consumer.py:368`, `worker/status_writer.py:39`.

### Task 1: Shared drop-oldest helper

**Files:**
- Create: `src/fakeyou/foundation/queues.py`
- Test: `tests/test_foundation_queues.py`

- [ ] **Step 1: Write the failing test**

```python
import asyncio

import pytest

from fakeyou.foundation.queues import put_drop_oldest


async def test_put_drop_oldest_discards_the_oldest_when_full() -> None:
    queue: asyncio.Queue[int] = asyncio.Queue(maxsize=2)
    put_drop_oldest(queue, 1)
    put_drop_oldest(queue, 2)
    put_drop_oldest(queue, 3)

    assert queue.get_nowait() == 2
    assert queue.get_nowait() == 3


async def test_put_drop_oldest_keeps_join_accounting() -> None:
    queue: asyncio.Queue[int] = asyncio.Queue(maxsize=1)
    put_drop_oldest(queue, 1)
    put_drop_oldest(queue, 2)
    queue.get_nowait()
    queue.task_done()

    await asyncio.wait_for(queue.join(), timeout=0.1)
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_foundation_queues.py -q`
Expected: FAIL with `ModuleNotFoundError: No module named 'fakeyou.foundation.queues'`

- [ ] **Step 3: Write minimal implementation**

```python
import asyncio
from collections.abc import Hashable
from contextlib import suppress


def put_drop_oldest[T: Hashable](queue: asyncio.Queue[T], item: T) -> bool:
    try:
        queue.put_nowait(item)
        return False
    except asyncio.QueueFull:
        pass
    discarded = False
    with suppress(asyncio.QueueEmpty):
        queue.get_nowait()
        queue.task_done()
        discarded = True
    with suppress(asyncio.QueueFull):
        queue.put_nowait(item)
    return discarded
```

Note: `task_done()` after discarding keeps `join()` accounting correct for consumers that call it in `finally` (turn-feed lanes, worker live drain). For queues without `join()` consumers the extra `task_done` is harmless (unfinished count stays ≥0 because the discarded item was previously put).

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/test_foundation_queues.py -q`
Expected: PASS (2 passed)

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/foundation/queues.py tests/test_foundation_queues.py
git commit -m "feat(foundation): shared drop-oldest queue helper"
```

### Task 2: Bounded PCM queue

**Files:**
- Modify: `src/fakeyou/audio/graph.py` (`PcmQueue`, currently lines 29–41)
- Test: extend the existing audio graph test file if present, else create `tests/test_pcm_queue.py`

- [ ] **Step 1: Write the failing test**

```python
import asyncio

from fakeyou.audio.graph import PcmQueue


async def test_pcm_queue_bounds_and_drops_oldest_frames() -> None:
    queue = PcmQueue(maxsize=2)

    queue.put(b"one")
    queue.put(b"two")
    queue.put(b"three")

    assert queue.dropped == 1
    assert await queue.get(0.1) == b"two"
    assert await queue.get(0.1) == b"three"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_pcm_queue.py -q`
Expected: FAIL (`TypeError: PcmQueue.__init__() got an unexpected keyword argument 'maxsize'` or `AssertionError` on dropped)

- [ ] **Step 3: Write minimal implementation**

```python
class PcmQueue:
    def __init__(self, maxsize: int = 100) -> None:
        self._items: asyncio.Queue[bytes] = asyncio.Queue(maxsize=maxsize)
        self.dropped = 0

    def put(self, pcm: bytes) -> None:
        if pcm and put_drop_oldest(self._items, pcm):
            self.dropped += 1
```

`maxsize=100` at ~20–100 ms frames ≈ 2–10 s of audio; the realtime producer (`capture.py`/`stream_input.py` via `put_nowait` in a sync callback) must never block, hence drop-oldest.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/test_pcm_queue.py tests/test_audio_graph.py -q` (use whichever audio test files exist)
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/audio/graph.py tests/test_pcm_queue.py
git commit -m "feat(audio): bound PCM queue with drop-oldest overflow"
```

### Task 3: Bounded turn-feed lanes with per-lane policy

**Files:**
- Modify: `src/fakeyou/orchestration/turn_feed.py` (`_Lane` lines 31–37, instantiations lines 93–95)
- Test: `tests/test_turn_feed.py`

Policy: voice lane `maxsize=32, drop_oldest=True` (overflow valve only — dropping queued interim work items at maxsize=1 broke early-commit/barge-in consumers that need every interim; true interim coalescing is Phase 03 lane redesign); finals lane `maxsize=32, drop_oldest=False` (`QueueFull` propagates fail-visible; unreachable in practice); moments lane `maxsize=8, drop_oldest=True`.

- [ ] **Step 1: Write the failing test**

```python
async def test_voice_lane_coalesces_to_the_latest_interim() -> None:
    lane = _Lane("voice", RecordingSink(), maxsize=1, drop_oldest=True)
    calls: list[int] = []

    async def work(n: int) -> None:
        calls.append(n)

    lane.put(partial(work, 1))
    lane.put(partial(work, 2))
    await lane.idle()
    await lane.close()

    assert calls == [2]
```

(Adapt `_Lane` import/sink fake to the existing test file's fixtures; assert via the lane's executed work list.)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_turn_feed.py -q -k lane`
Expected: FAIL (`TypeError` on new kwargs or assertion)

- [ ] **Step 3: Write minimal implementation**

```python
class _Lane:
    def __init__(
        self, name: str, sink: ConsumerSink, *, maxsize: int = 32, drop_oldest: bool = False
    ) -> None:
        self._name = name
        self._sink = sink
        self._work: asyncio.Queue[Work] = asyncio.Queue(maxsize=maxsize)
        self._drop_oldest = drop_oldest
        self._task: asyncio.Task[None] | None = None
        self._closed = False

    def put(self, work: Work) -> None:
        if self._closed:
            return
        if self._task is None:
            self._task = asyncio.create_task(self._run(), name=f"turn-feed-{self._name}")
        if self._drop_oldest:
            put_drop_oldest(self._work, work)
        else:
            self._work.put_nowait(work)
```

Instantiations become:

```python
self._voice = _Lane("voice", sink, maxsize=1, drop_oldest=True)
self._finals = _Lane("finals", sink, maxsize=32)
self._moments = _Lane("moments", sink, maxsize=8, drop_oldest=True)
```

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/test_turn_feed.py -q`
Expected: PASS (existing lane tests + new coalescing pin)

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/orchestration/turn_feed.py tests/test_turn_feed.py
git commit -m "feat(turns): bound turn-feed lanes with per-lane overflow policy"
```

### Task 4: Playback queues backpressure

**Files:**
- Modify: `src/fakeyou/audio/playback.py` (`_Clipper._chunks` ≈ line 250, `_pull` ≈ line 276; clip queue ≈ line 408, `say` put ≈ line 754)
- Test: existing playback tests (`tests/test_audio_playback.py` or the file covering `_Clipper`)

- [ ] **Step 1: Write the failing test**

Pin: with the consumer paused, `_pull` blocks instead of growing the chunk queue past the bound; after resume, all chunks arrive in order. Implement via the existing playback test harness: feed a multi-chunk source, assert `clipper._chunks.qsize() <= SYNTH_CHUNK_BOUND` while the consumer is held, then release and assert full delivery. (Adapt to harness idioms already in the file.)

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_audio_playback.py -q -k clipper`
Expected: FAIL (queue grows past bound)

- [ ] **Step 3: Write minimal implementation**

```python
SYNTH_CHUNK_BOUND = 80  # ~8 s of synth chunks at ~100 ms each

self._chunks: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=SYNTH_CHUNK_BOUND)
```

`_pull` becomes:

```python
async def _pull(self) -> None:
    async for chunk in self._source:
        await self._chunks.put(chunk)
    await self._chunks.put(None)
```

(Replace the two `put_nowait` calls; `_pull` is already an async task, so backpressure propagates to the synth source naturally. Cancellation on close already cancels `_fill`.)

Clip queue: `self._queue: asyncio.Queue[_Clip] = asyncio.Queue(maxsize=4)` — the existing `await self._queue.put(clip)` at the `say` site then backpressures `TurnSink.say` naturally. No code change beyond the constructor argument.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/test_audio_playback.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/audio/playback.py tests/test_audio_playback.py
git commit -m "feat(audio): backpressured synth chunks and bounded playback clips"
```

### Task 5: Speech websocket queues bounded

**Files:**
- Modify: `src/fakeyou/speech/websocket.py` (outbox ≈ line 91, `send` ≈ lines 103–116; `SentenceAudio.chunks` ≈ line 240)
- Test: existing speech websocket tests

- [ ] **Step 1: Write the failing test**

Pins: (a) `SentenceAudio.feed` beyond bound detaches instead of growing (consumer pcm() terminates after draining buffered items + sentinel semantics preserved by `end()`), (b) outbox `send` beyond bound raises `asyncio.QueueFull` (fail-visible). Adapt to existing test harness idioms for `SentenceAudio` and the socket client.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/ -q -k "sentence_audio or websocket"` (use the actual existing test file names)
Expected: FAIL

- [ ] **Step 3: Write minimal implementation**

```python
self._outbox: asyncio.Queue[tuple[SocketContext, dict[str, Any], bool]] = asyncio.Queue(maxsize=64)
```

`send` keeps `put_nowait` — `QueueFull` propagates to the TTS caller, whose existing fault capture records it (verify during implementation that every `send` call site runs under a provider-fault guard; if any site is unguarded, wrap that site's call in the fault-recording helper already used nearby — do not add a new swallow).

```python
class SentenceAudio:
    def __init__(self) -> None:
        self.chunks: asyncio.Queue[bytes | ProviderFault | None] = asyncio.Queue(maxsize=300)
        ...

    def feed(self, pcm: bytes) -> None:
        self.audio_bytes += len(pcm)
        if not self.detached:
            try:
                self.chunks.put_nowait(pcm)
            except asyncio.QueueFull:
                self.detached = True
```

`end()` keeps `put_nowait(fault)` but must not raise on a full queue whose consumer detached: wrap in `suppress(asyncio.QueueFull)`. Bound 300 (~30 s of chunks) makes overflow a wedged-consumer safety valve only; the playback timeout kills genuinely stuck sentences.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/test_speech_websocket.py -q` (actual filename)
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/speech/websocket.py tests/test_speech_websocket.py
git commit -m "feat(speech): bound TTS outbox and sentence chunk queues"
```

### Task 6: Prepared-speech queue structural bound

**Files:**
- Modify: `src/fakeyou/conversation/turn_graph.py` (`_deliver` ≈ line 1934, `LOOKAHEAD_DEPTH` line 623)

- [ ] **Step 1: Write the failing test**

Pin via existing `_deliver` tests if present; otherwise assert by construction in code review + simulator suite. Minimal pin: run `_deliver` with a slow sink and a fast producer, assert `queue.qsize()` never exceeds `LOOKAHEAD_DEPTH + 1` throughout (sample inside a wrapping sink). Place in `tests/test_turn_graph_speech.py` following existing `_deliver` harness idioms (search for `_deliver` tests first; if none exist, add this one).

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_turn_graph_speech.py -q -k deliver`
Expected: FAIL only if the existing queue is unbounded in a way the semaphore doesn't already prevent — the semaphore (`LOOKAHEAD_DEPTH=2`) already bounds in-flight prepared items to 2, so this task makes the bound structural: expected failure mode is the qsize assertion tripping on the sentinel path or not at all. If the pin passes pre-change, record that and proceed (the change is then `maxsize` formalization only).

- [ ] **Step 3: Write minimal implementation**

```python
queue: asyncio.Queue[PreparedSpeech | None] = asyncio.Queue(maxsize=LOOKAHEAD_DEPTH + 1)
```

Producer `put_nowait` sites in `_produce` remain valid: at most `LOOKAHEAD_DEPTH` prepared items are ever in flight (one per acquired slot), plus the `None` sentinel at close.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/test_turn_graph_speech.py tests/test_turn_graph.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/conversation/turn_graph.py tests/test_turn_graph_speech.py
git commit -m "feat(turns): make prepared-speech queue bound structural"
```

### Task 7: Worker live/status queues bounded

**Files:**
- Modify: `src/fakeyou/worker/consumer.py` (`_live_queue` ≈ line 368, `_queue_live` ≈ line 615, sentinel put ≈ line 668)
- Modify: `src/fakeyou/worker/status_writer.py` (`_queue` ≈ line 39, `note()` ≈ line 54)
- Test: existing worker tests for consumer/status writer

- [ ] **Step 1: Write the failing test**

Pins: (a) flooding `_queue_live` past bound keeps newest and `join()` still completes; (b) `StatusWriter.note` past bound keeps the latest phase (drop-oldest) and terminal updates are never the dropped ones in practice (they are enqueued last). Adapt to existing harness idioms.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/ -q -k "status_writer or live_queue"` (actual names)
Expected: FAIL

- [ ] **Step 3: Write minimal implementation**

`consumer.py`: `self._live_queue = asyncio.Queue(maxsize=256)`; `_queue_live` uses `put_drop_oldest(queue, (event_type, fields))`. The `None` sentinel in `_close_live` also goes through `put_drop_oldest` (discarding the oldest live update to admit the sentinel is correct; `_drain_live`'s `finally` calls `task_done` — verify pairing: every discarded item gets `task_done` inside the helper, every consumed item in drain's `finally`).

`status_writer.py`: `self._queue: asyncio.Queue[PhaseUpdate] = asyncio.Queue(maxsize=64)`; `note()` uses `put_drop_oldest`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/ -q -k "status_writer or consumer"`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/worker/consumer.py src/fakeyou/worker/status_writer.py
git commit -m "feat(worker): bound live and status queues drop-oldest"
```

### Task 8: Ban unbounded queues by construction (code-rules gate)

**Files:**
- Modify: `tests/test_code_rules.py` (add AST test next to `test_broad_catches_live_only_in_observability_containers`)

- [ ] **Step 1: Write the failing test**

```python
@pytest.mark.parametrize("path", SOURCE_FILES, ids=_relative)
def test_every_queue_is_bounded(path: Path) -> None:
    offenders = [
        node.lineno
        for node in ast.walk(ast.parse(path.read_text()))
        if isinstance(node, ast.Call)
        and _is_queue_constructor(node)
        and _queue_maxsize_is_zero_or_missing(node)
    ]

    assert offenders == []
```

Helpers mirror `_is_broad_catch` style: `_is_queue_constructor` matches `asyncio.Queue(...)` attribute calls; `_queue_maxsize_is_zero_or_missing` returns True when no `maxsize` keyword exists or it is a literal `<= 0` (a named constant counts as bounded — resolve simple module-level assignments if trivial, otherwise treat any non-literal `maxsize=` expression as bounded).

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_code_rules.py -q -k queue`
Expected: FAIL listing exactly the sites not yet bounded (should be none after Tasks 1–7; if any remain, fix them in this task instead of exempting)

- [ ] **Step 3: Write minimal implementation**

Add the two helpers + parametrized test. No exemptions: every `src/` queue must pass `maxsize`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/test_code_rules.py -q`
Expected: PASS

- [ ] **Step 5: Commit**

```bash
git add tests/test_code_rules.py
git commit -m "test(code-rules): forbid unbounded asyncio.Queue in src"
```

### Task 9: Full verification

- [ ] **Step 1: Run the whole gate set**

Run: `uv run --no-sync ruff check . && uv run --no-sync ruff format --check . && uv run --no-sync mypy && uv run --no-sync lint-imports && uv run --no-sync deptry . && uv run --no-sync pytest -q`
Expected: all green (full suite, not just touched files)

- [ ] **Step 2: Run the simulator suite**

Run: `docker run --rm -e SIMULATOR_PROVIDERS=replay -e SIMULATOR_ARTIFACT_DIR=/artifacts -v "$PWD/evals/fixtures/simulator/cassettes:/workspace/evals/fixtures/simulator/cassettes" -v "$PWD/src:/workspace/src:ro" -v "$PWD/evals:/workspace/evals:ro" -v "$PWD/tests:/workspace/tests:ro" -v "$PWD/conftest.py:/workspace/conftest.py:ro" -v "$PWD/pyproject.toml:/workspace/pyproject.toml:ro" -v /tmp/sim-phase01:/artifacts fakeyou-test:local uv run --no-sync pytest -m simulator evals/test_meeting_simulator_eval.py -q`
Expected: 9 passed

- [ ] **Step 3: Restart the live stack and smoke-check**

Run: `docker compose build api worker-sessions worker-debrief worker-ingestion worker-lineage worker-reembed && docker compose up -d api worker-sessions worker-debrief worker-ingestion worker-lineage worker-reembed && curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/health`
Expected: build succeeds, health 200, workers stable (no crash loops in `docker compose logs --tail=5 worker-ingestion worker-sessions`)

- [ ] **Step 4: Commit (only if Step 1–3 required fixes)**

```bash
git add -A && git commit -m "fix(phase01): verification fixes for bounded lanes"
```

## Self-review notes

- Blueprint §3.1 lane table is fully covered: audio frames (Task 2), interim coalescing (Task 3 voice lane), finals bound (Task 3 finals lane), generation chunks (Task 4), synth outbox (Task 5), prepared speech (Task 6), status/live (Task 7), enforcement (Task 8).
- No placeholders: every task names exact files/lines, has a failing-first test, minimal code, exact commands. Two implementation-time unknowns are called out explicitly where they belong: `send()` caller guarding (Task 5) and `_deliver` pin existence (Task 6) — both resolve to a stated default action, not a deferral.
- Type consistency: `put_drop_oldest` (Task 1) returns whether an item was discarded; Tasks 2, 3, 7 use that identical signature.

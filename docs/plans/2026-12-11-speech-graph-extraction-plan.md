# Speech Graph Extraction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use galyarder-framework:subagent-driven-development (recommended) or galyarder-framework:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the speech-graph machinery out of `conversation/turn_graph.py` into a focused `conversation/speech_graph.py`, with zero behavior change.

**Architecture:** Two verbatim chunks move: the speech runtime types (`ReplyStreams`, `SpeechRuntime`, `SpeechInput`, `SpeechState`, `TurnDropped`) and the graph nodes/helpers from `_RecordingSink` through `build_speech_graph` (end of file). `turn_graph.py` imports the names back; `speech_graph.py` imports only lower layers (`turn_runtime`, `delivery`, `floor`, `reply_planner`, speech contract, observability/foundation), never `turn_graph`. `TurnSink` stays in `turn_graph.py` (it is the sink implementation the graph consumes via protocol).

**Tech Stack:** Python 3.12, langgraph state graph, pytest (full suite + simulator as behavior oracle), ruff/mypy/lint-imports.

**Design source:** `docs/plans/2026-12-11-fakeyou-v2-voice-engine-blueprint.md` §3/§5; previous slices `docs/plans/2026-12-11-conversation-engine-extraction-plan.md`, `docs/plans/2026-12-11-delivery-extraction-plan.md`.

## File map

- Create: `src/fakeyou/conversation/speech_graph.py` — speech runtime types + graph nodes + builder.
- Modify: `src/fakeyou/conversation/turn_graph.py` — delete moved chunks, import names back, extend `__all__` for public re-exports (`SpeechRuntime`, `SpeechInput`, `SpeechState`, `build_speech_graph`).
- No test changes expected: existing imports through `turn_graph` keep working via re-export.

### Task 1: Extract speech graph

**Files:**
- Create: `src/fakeyou/conversation/speech_graph.py`
- Modify: `src/fakeyou/conversation/turn_graph.py`

- [ ] **Step 1: Snapshot the move boundaries**

Run: `grep -n "^class ReplyStreams\|^class SpeechRuntime\|^class _RecordingSink\|^def build_speech_graph" src/fakeyou/conversation/turn_graph.py`
Expected: `ReplyStreams` ≈ 276, `SpeechRuntime` ≈ 282, `_RecordingSink` ≈ 1246, `build_speech_graph` last in file (file ends ≈ 1611).

- [ ] **Step 2: Cut both chunks into the new module verbatim**

Chunk A: `ReplyStreams` through `TurnDropped` (ends before `class TurnSink`). Chunk B: `_RecordingSink` through end of file. New module imports: copy `turn_graph.py`'s import block, then let ruff prune unused; `TurnSink` is NOT moved (it stays and consumes the `SentenceSink` protocol from `delivery.py` as today).

- [ ] **Step 3: Import back in turn_graph**

Import every moved name still referenced by the remainder (compute by word search): expected `ReplyStreams` (if referenced), `SpeechRuntime`, `SpeechInput`, `SpeechState`, `TurnDropped`, `build_speech_graph`, plus `SpeakUpdate` if defined in the moved range and referenced. Add public names to `__all__`.

- [ ] **Step 4: Verify no behavior change**

Run: `uv run --no-sync pytest tests/test_turn_graph_speech.py tests/test_turn_graph_draft.py tests/test_turn_graph.py tests/test_playback_stream.py tests/test_actor_early_commit.py -q`
Expected: all green, zero test edits.

Run: `uv run --no-sync ruff check . && uv run --no-sync ruff format --check . && uv run --no-sync mypy && uv run --no-sync lint-imports && uv run --no-sync deptry .`
Expected: all clean (lint-imports contracts still kept: `speech_graph` sits in the conversation layer).

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/conversation/speech_graph.py src/fakeyou/conversation/turn_graph.py
git commit -m "refactor(turns): extract speech graph nodes"
```

### Task 2: Full verification

- [ ] **Step 1: Full suite**

Run: `uv run --no-sync pytest -q`
Expected: all green (145 skipped env-gated as baseline)

- [ ] **Step 2: Simulator suite**

Run: `docker run --rm -e SIMULATOR_PROVIDERS=replay -e SIMULATOR_ARTIFACT_DIR=/artifacts -v "$PWD/evals/fixtures/simulator/cassettes:/workspace/evals/fixtures/simulator/cassettes" -v "$PWD/src:/workspace/src:ro" -v "$PWD/evals:/workspace/evals:ro" -v "$PWD/tests:/workspace/tests:ro" -v "$PWD/conftest.py:/workspace/conftest.py:ro" -v "$PWD/pyproject.toml:/workspace/pyproject.toml:ro" -v /tmp/sim-speech-graph:/artifacts fakeyou-test:local uv run --no-sync pytest -m simulator evals/test_meeting_simulator_eval.py -q`
Expected: 9 passed

## Self-review notes

- Behavior preservation is the whole point: no logic edits during the move; test changes required by the extraction are defects in the move and fixed in the move, except source-text pins (already reading multiple modules where needed).
- Later slices (not this plan): speech assembly and recovery remainder of `turn_graph.py`, then the two-tier admission flip gated on shadow agreement data from live sessions.

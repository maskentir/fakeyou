# Delivery Extraction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use galyarder-framework:subagent-driven-development (recommended) or galyarder-framework:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the sentence-delivery machinery (`SentenceSink` protocol, `LOOKAHEAD_DEPTH`, `_deliver`/`_produce`/`_close_producer`/`_close_queued`) out of `conversation/turn_graph.py` into a focused `conversation/delivery.py`, with zero behavior change.

**Architecture:** Two verbatim chunks move: the lookahead constant + sink protocol near the top of `turn_graph.py`, and the delivery functions further down. `turn_graph.py` imports them back (`LOOKAHEAD_DEPTH`, `SentenceSink`, `_deliver`) and re-exports the public names via `__all__`, so every existing import path keeps working. `delivery.py` imports only the speech contract and reply planner — never `turn_graph`.

**Tech Stack:** Python 3.12, pytest (turn-graph speech family + full suite + simulator as behavior oracle), ruff/mypy/lint-imports.

**Design source:** `docs/plans/2026-12-11-fakeyou-v2-voice-engine-blueprint.md` §3/§5; previous slice `docs/plans/2026-12-11-conversation-engine-extraction-plan.md`.

## File map

- Create: `src/fakeyou/conversation/delivery.py` — `LOOKAHEAD_DEPTH`, `SentenceSink`, `_deliver`, `_produce`, `_close_producer`, `_close_queued`.
- Modify: `src/fakeyou/conversation/turn_graph.py` — delete moved chunks, import back, extend `__all__`.
- No test changes expected: existing imports through `turn_graph` (incl. `LOOKAHEAD_DEPTH` in speech tests) must keep working via re-export.

### Task 1: Extract delivery machinery

**Files:**
- Create: `src/fakeyou/conversation/delivery.py`
- Modify: `src/fakeyou/conversation/turn_graph.py`

- [ ] **Step 1: Snapshot the move boundaries**

Run: `grep -n "^LOOKAHEAD_DEPTH\|^class SentenceSink\|^async def _deliver\|^def _reply_stream" src/fakeyou/conversation/turn_graph.py`
Expected: `LOOKAHEAD_DEPTH`+`SentenceSink` block near the top (~line 277), `_deliver` at ~1587 ending before `_reply_stream`.

- [ ] **Step 2: Cut both chunks into the new module verbatim**

Chunk A: `LOOKAHEAD_DEPTH = 2` through the end of `SentenceSink` protocol (blank-line separated). Chunk B: `async def _deliver` through `_close_queued` (up to `_reply_stream`). New module imports: `asyncio`, `AsyncIterator` from `collections.abc`, `Protocol` from `typing`, `PreparedSpeech` from `fakeyou.speech.contract`, `SpokenChunk` from `fakeyou.conversation.reply_planner`.

- [ ] **Step 3: Import back in turn_graph**

Add `from fakeyou.conversation.delivery import LOOKAHEAD_DEPTH, SentenceSink, _deliver` in sorted position among the `fakeyou.conversation` imports; add `"LOOKAHEAD_DEPTH"` and `"SentenceSink"` to `__all__` (sorted, ruff RUF022 governs order).

- [ ] **Step 4: Verify no behavior change**

Run: `uv run --no-sync pytest tests/test_turn_graph_speech.py tests/test_turn_graph_draft.py tests/test_turn_graph.py tests/test_playback_stream.py -q`
Expected: all green, zero test edits.

Run: `uv run --no-sync ruff check . && uv run --no-sync ruff format --check . && uv run --no-sync mypy && uv run --no-sync lint-imports && uv run --no-sync deptry .`
Expected: all clean.

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/conversation/delivery.py src/fakeyou/conversation/turn_graph.py
git commit -m "refactor(turns): extract sentence delivery machinery"
```

### Task 2: Full verification

- [ ] **Step 1: Full suite**

Run: `uv run --no-sync pytest -q`
Expected: all green (145 skipped env-gated as baseline)

- [ ] **Step 2: Simulator suite**

Run: `docker run --rm -e SIMULATOR_PROVIDERS=replay -e SIMULATOR_ARTIFACT_DIR=/artifacts -v "$PWD/evals/fixtures/simulator/cassettes:/workspace/evals/fixtures/simulator/cassettes" -v "$PWD/src:/workspace/src:ro" -v "$PWD/evals:/workspace/evals:ro" -v "$PWD/tests:/workspace/tests:ro" -v "$PWD/conftest.py:/workspace/conftest.py:ro" -v "$PWD/pyproject.toml:/workspace/pyproject.toml:ro" -v /tmp/sim-delivery:/artifacts fakeyou-test:local uv run --no-sync pytest -m simulator evals/test_meeting_simulator_eval.py -q`
Expected: 9 passed

- [ ] **Step 3: Stack smoke**

Run: `docker compose build api worker-sessions && docker compose up -d api worker-sessions && curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/health`
Expected: health 200

## Self-review notes

- Behavior preservation is the whole point: no logic edits during the move; any test change required by the extraction is a defect in the move, except source-text pins (already reading both modules where needed from the previous slice).
- Later slices (not this plan): draft glue extraction, then the two-tier admission flip gated on shadow agreement data from live sessions.

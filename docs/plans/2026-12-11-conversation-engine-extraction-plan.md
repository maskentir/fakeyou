# Conversation Engine Extraction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use galyarder-framework:subagent-driven-development (recommended) or galyarder-framework:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Extract the turn contracts, runtime state helpers, and routing state machine out of `conversation/turn_graph.py` into a focused `conversation/turn_runtime.py` module, with zero behavior change.

**Architecture:** Move the contiguous block (speaker/planning protocols, `TurnContext` protocol, runtime guard helpers, `TurnInput`/`TurnGraphState` TypedDicts, `route_after_ingest`/`route_after_participation`) verbatim into the new module; `turn_graph.py` imports the names back so every existing import path kept working (re-export surface unchanged). `turn_runtime` imports only lower layers (`turn_judge`, `reply_draft`, `participation_decision`, `turn_queue`, foundation), never `turn_graph`, so no cycles. The remaining turn graph keeps nodes, speech delivery, draft glue, and planning.

**Tech Stack:** Python 3.12, pytest (full suite + simulator as behavior oracle), ruff/mypy/lint-imports.

**Design source:** `docs/plans/2026-12-11-fakeyou-v2-voice-engine-blueprint.md` §3/§5.

## File map

- Create: `src/fakeyou/conversation/turn_runtime.py` — moved contracts/helpers/routing.
- Modify: `src/fakeyou/conversation/turn_graph.py` — delete moved block, import names back.
- No test changes: existing imports through `turn_graph` must keep working via re-export.

### Task 1: Extract turn contracts, helpers, and routing

**Files:**
- Create: `src/fakeyou/conversation/turn_runtime.py`
- Modify: `src/fakeyou/conversation/turn_graph.py` (moved block ≈ lines 105–543: `Speaker` protocol at 105 through `route_after_participation` ending before `_prefetch_judgement` at 544)

- [ ] **Step 1: Snapshot the move boundary**

Run: `grep -n "^class Speaker\|^def route_after_participation\|^def _prefetch_judgement" src/fakeyou/conversation/turn_graph.py`
Expected: Speaker at line 105, `_prefetch_judgement` at 544 (boundaries may have shifted by a few lines; re-derive before cutting).

- [ ] **Step 2: Cut the block into the new module with only the imports it needs**

Copy lines from `class Speaker` through the end of `route_after_participation` into `turn_runtime.py`. Assemble imports by running `ruff check`/`mypy` and adding exactly the missing ones (expected: `turn_judge` window/judging types, `reply_draft.ReplyDrafts`, `participation_decision.ParticipationDecision`, `turn_queue` scopes, foundation transcript/participation types, `JournalSink`). Delete the block from `turn_graph.py`.

- [ ] **Step 3: Re-export from turn_graph**

In `turn_graph.py` add one import of every moved public name (protocols, `TurnContext`, `TurnInput`, `TurnGraphState`, `route_after_ingest`, `route_after_participation`, helper functions used later in the file such as `_turn_current`, `turn_drop_outcome`, `tool_start_hook`, `take_floor_for_final`, `Speaker`, `PlannedTurn`, `StateAnswer`, `BoundEffects`, `CommandPort`, `SentenceLimits`, `EarlyGate`, `Responder`/`WholeResponder`/`StreamTurnFactory` if they fall inside the block). Private helpers used only inside the moved block travel with it.

- [ ] **Step 4: Verify no behavior change**

Run: `uv run --no-sync pytest tests/test_turn_graph.py tests/test_turn_graph_draft.py tests/test_turn_graph_speech.py tests/test_actor_early_commit.py tests/test_actor_judge_barge_in.py tests/test_participation.py tests/test_participation_authority.py -q`
Expected: all green, zero test edits.

Run: `uv run --no-sync ruff check . && uv run --no-sync ruff format --check . && uv run --no-sync mypy && uv run --no-sync lint-imports && uv run --no-sync deptry .`
Expected: all clean (lint-imports contracts still kept: `turn_runtime` sits in the same conversation layer).

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/conversation/turn_runtime.py src/fakeyou/conversation/turn_graph.py
git commit -m "refactor(turns): extract turn contracts, helpers, and routing"
```

### Task 2: Full verification

- [ ] **Step 1: Full suite**

Run: `uv run --no-sync pytest -q`
Expected: all green (145 skipped env-gated as baseline)

- [ ] **Step 2: Simulator suite**

Run: `docker run --rm -e SIMULATOR_PROVIDERS=replay -e SIMULATOR_ARTIFACT_DIR=/artifacts -v "$PWD/evals/fixtures/simulator/cassettes:/workspace/evals/fixtures/simulator/cassettes" -v "$PWD/src:/workspace/src:ro" -v "$PWD/evals:/workspace/evals:ro" -v "$PWD/tests:/workspace/tests:ro" -v "$PWD/conftest.py:/workspace/conftest.py:ro" -v "$PWD/pyproject.toml:/workspace/pyproject.toml:ro" -v /tmp/sim-engine1:/artifacts fakeyou-test:local uv run --no-sync pytest -m simulator evals/test_meeting_simulator_eval.py -q`
Expected: 9 passed

- [ ] **Step 3: Stack smoke**

Run: `docker compose build api worker-sessions && docker compose up -d api worker-sessions && curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:8000/health`
Expected: health 200, workers start clean

## Self-review notes

- Behavior preservation is the whole point of this slice: no logic edits during the move; any test change required by the extraction is treated as a defect in the move and fixed in the move, not in tests.
- Later slices (not this plan): draft glue, delivery machinery, then the two-tier admission flip gated on shadow agreement data from live sessions.

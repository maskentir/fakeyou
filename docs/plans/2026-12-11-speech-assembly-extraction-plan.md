# Speech Assembly Extraction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use galyarder-framework:subagent-driven-development (recommended) or galyarder-framework:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the speech assembly machinery out of `conversation/turn_graph.py` into a focused `conversation/speech_assembly.py`, with zero behavior change.

**Architecture:** Three verbatim chunks move: `TurnSink`, the speech-context helpers (`_turn_scope`, `_turn_whole`, `_speech_context`, `_drop_detail`, `_raise_reply_failure`, `_finish_turn`), and the cue/gated/recovery block (`Farewell`, `_speak_reply`, cue helpers, `_held`, `_turn_dropped`, `_speak_state_bound`, `recover_turn`, `_settle_outcome`, `_drain_pending`, `drain_turns`). `turn_graph.py` imports the names back; `speech_assembly.py` imports only lower layers (`turn_runtime`, `delivery`, `draft_runtime`, `speech_graph`, floor, thinking_cue), never `turn_graph`.

**Tech Stack:** Python 3.12, pytest (full suite + simulator as behavior oracle), ruff/mypy/lint-imports.

**Design source:** `docs/plans/2026-12-11-fakeyou-v2-voice-engine-blueprint.md` §3/§5.

## File map

- Create: `src/fakeyou/conversation/speech_assembly.py` — sink, context helpers, cue/recovery machinery.
- Modify: `src/fakeyou/conversation/turn_graph.py` — delete moved chunks, import names back, extend `__all__` for public re-exports (`TurnSink`).
- No test changes expected: existing imports through `turn_graph` keep working via re-export; source-pin tests already read multiple modules where needed.

### Task 1: Extract speech assembly

**Files:**
- Create: `src/fakeyou/conversation/speech_assembly.py`
- Modify: `src/fakeyou/conversation/turn_graph.py`

- [ ] **Step 1: Snapshot the move boundaries**

Run: `grep -n "^class TurnSink\|^def _turn_scope\|^async def with_evidence\|^@dataclass\|^class Farewell\|^async def _chat_reading" src/fakeyou/conversation/turn_graph.py`
Expected: `TurnSink` ≈ 290, `_turn_scope` ≈ 407, `with_evidence` ≈ 487 (stays), `Farewell` decorator ≈ 653, `_chat_reading` ≈ 912 (stays).

- [ ] **Step 2: Cut the three chunks into the new module verbatim**

Chunk A: `class TurnSink` through its end (before `_turn_scope`). Chunk B: `_turn_scope` through `_finish_turn` (ends before `with_evidence`). Chunk C: `@dataclass class Farewell` through `drain_turns` (ends before `_chat_reading`). New module imports: copy `turn_graph.py`'s import block, then let ruff prune unused; add `TurnContext` etc. from `turn_runtime` if not already present via the copied block.

- [ ] **Step 3: Import back in turn_graph**

Import every moved name still referenced by the remainder (compute by word search): expected `TurnSink`, `_speech_context`, `_finish_turn`, `_speak_reply`, `_held`, `drain_turns`, `recover_turn`, `_turn_scope`/`_turn_whole` if referenced, `Farewell` if referenced. Add `TurnSink` to `__all__`.

- [ ] **Step 4: Verify no behavior change**

Run: `uv run --no-sync pytest tests/test_turn_graph_speech.py tests/test_turn_graph_draft.py tests/test_turn_graph.py tests/test_actor_early_commit.py tests/test_actor_judge_barge_in.py tests/test_participation.py tests/test_participation_authority.py tests/test_turn_graph_barge_in.py tests/test_turn_graph_recovery.py tests/test_turn_graph_nonstreamed.py tests/test_turn_graph_reply_path.py tests/test_turn_graph_sync_parity.py tests/test_turn_graph_whole_adapter.py tests/test_turn_graph_fault_close.py -q`
Expected: all green, zero test logic edits (source-pin reads may need the new module added — that is a move defect to fix in the pins, not a behavior change).

Run: `uv run --no-sync ruff check . && uv run --no-sync ruff format --check . && uv run --no-sync mypy && uv run --no-sync lint-imports && uv run --no-sync deptry .`
Expected: all clean.

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/conversation/speech_assembly.py src/fakeyou/conversation/turn_graph.py
git commit -m "refactor(turns): extract speech assembly machinery"
```

### Task 2: Full verification

- [ ] **Step 1: Full suite**

Run: `uv run --no-sync pytest -q`
Expected: all green (145 skipped env-gated as baseline)

- [ ] **Step 2: Simulator suite**

Run: `docker run --rm -e SIMULATOR_PROVIDERS=replay -e SIMULATOR_ARTIFACT_DIR=/artifacts -v "$PWD/evals/fixtures/simulator/cassettes:/workspace/evals/fixtures/simulator/cassettes" -v "$PWD/src:/workspace/src:ro" -v "$PWD/evals:/workspace/evals:ro" -v "$PWD/tests:/workspace/tests:ro" -v "$PWD/conftest.py:/workspace/conftest.py:ro" -v "$PWD/pyproject.toml:/workspace/pyproject.toml:ro" -v /tmp/sim-speech-assembly:/artifacts fakeyou-test:local uv run --no-sync pytest -m simulator evals/test_meeting_simulator_eval.py -q`
Expected: 9 passed

## Self-review notes

- Behavior preservation is the whole point: no logic edits during the move; test changes required by the extraction are defects in the move and fixed in the move, except source-text pins, which now read both modules.
- Later slices (not this plan): chat machinery and turn execution remainder, then the two-tier admission flip gated on shadow agreement data from live sessions.

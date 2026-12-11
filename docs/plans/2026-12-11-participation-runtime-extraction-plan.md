# Participation Runtime Extraction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use galyarder-framework:subagent-driven-development (recommended) or galyarder-framework:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the participation/admission flow out of `conversation/turn_graph.py` into a focused `conversation/participation_runtime.py`, with zero behavior change.

**Architecture:** One verbatim chunk moves: `_prefetch_judgement`, `_participate` (including the shadow fast-path journaling), `_final_of`, `_admit_final`, `ingest_turn`, `record_turn_failure`. `turn_graph.py` imports the names back; `participation_runtime.py` imports only lower layers (`turn_runtime`, `draft_runtime`, `speech_assembly`, `participation_graph`, `turn_judge`, `fast_path`), never `turn_graph`. Graph wiring (`_TurnNodes`, `TurnRunner`, `build_turn_graph`) stays.

**Tech Stack:** Python 3.12, pytest (full suite + simulator as behavior oracle), ruff/mypy/lint-imports.

**Design source:** `docs/plans/2026-12-11-fakeyou-v2-voice-engine-blueprint.md` §3/§5.

## File map

- Create: `src/fakeyou/conversation/participation_runtime.py` — moved flow.
- Modify: `src/fakeyou/conversation/turn_graph.py` — delete moved chunk, import names back, extend `__all__` for public re-exports if any external importer needs them.
- No test changes expected: existing imports through `turn_graph` keep working via re-export; source-pin tests already read multiple modules where needed.

### Task 1: Extract participation runtime

**Files:**
- Create: `src/fakeyou/conversation/participation_runtime.py`
- Modify: `src/fakeyou/conversation/turn_graph.py`

- [ ] **Step 1: Snapshot the move boundaries**

Run: `grep -n "^def _prefetch_judgement\|^async def _participate\|^def _final_of\|^async def _admit_final\|^async def ingest_turn\|^async def record_turn_failure\|^@dataclass" src/fakeyou/conversation/turn_graph.py`
Expected: `_prefetch_judgement` first, `record_turn_failure` last before the `_TurnNodes` dataclass.

- [ ] **Step 2: Cut the chunk into the new module verbatim**

Chunk: `_prefetch_judgement` through `record_turn_failure` (just before the `_TurnNodes` decorator). New module imports: copy `turn_graph.py`'s import block, then let ruff prune unused.

- [ ] **Step 3: Import back in turn_graph**

Import every moved name still referenced by the remainder (compute by word search): expected `_participate` (node), `_admit_final` (node + speak route), `ingest_turn` (runner), `record_turn_failure` (runner), `_prefetch_judgement` (refresh node), `_final_of` (admission flow). Add public names (none expected beyond those) to `__all__` only if an external importer needs them.

- [ ] **Step 4: Verify no behavior change**

Run: `uv run --no-sync pytest tests/test_turn_graph.py tests/test_turn_graph_draft.py tests/test_turn_graph_speech.py tests/test_actor_early_commit.py tests/test_actor_judge_barge_in.py tests/test_participation.py tests/test_participation_authority.py tests/test_turn_graph_barge_in.py tests/test_turn_graph_recovery.py -q`
Expected: all green, zero test logic edits.

Run: `uv run --no-sync ruff check . && uv run --no-sync ruff format --check . && uv run --no-sync mypy && uv run --no-sync lint-imports && uv run --no-sync deptry .`
Expected: all clean.

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/conversation/participation_runtime.py src/fakeyou/conversation/turn_graph.py
git commit -m "refactor(turns): extract participation runtime flow"
```

### Task 2: Full verification

- [ ] **Step 1: Full suite**

Run: `uv run --no-sync pytest -q`
Expected: all green (145 skipped env-gated as baseline)

- [ ] **Step 2: Simulator suite**

Run: `docker run --rm -e SIMULATOR_PROVIDERS=replay -e SIMULATOR_ARTIFACT_DIR=/artifacts -v "$PWD/evals/fixtures/simulator/cassettes:/workspace/evals/fixtures/simulator/cassettes" -v "$PWD/src:/workspace/src:ro" -v "$PWD/evals:/workspace/evals:ro" -v "$PWD/tests:/workspace/tests:ro" -v "$PWD/conftest.py:/workspace/conftest.py:ro" -v "$PWD/pyproject.toml:/workspace/pyproject.toml:ro" -v /tmp/sim-participation:/artifacts fakeyou-test:local uv run --no-sync pytest -m simulator evals/test_meeting_simulator_eval.py -q`
Expected: 9 passed

## Self-review notes

- Behavior preservation is the whole point: no logic edits during the move; test changes required by the extraction are defects in the move and fixed in the move, except source-text pins, which now read both modules.
- Later slices (not this plan): remaining wiring in `turn_graph.py` (nodes/runner) stays as composition; the two-tier admission flip remains gated on shadow agreement data from an admitted live session.

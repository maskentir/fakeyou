# Draft Runtime Extraction Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use galyarder-framework:subagent-driven-development (recommended) or galyarder-framework:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Move the speculative-draft glue and its planning helpers out of `conversation/turn_graph.py` into a focused `conversation/draft_runtime.py`, with zero behavior change.

**Architecture:** Three verbatim chunks move: `_turn_responder`, the planning helpers (`reading_of`, `plan_for`, outcome/language notes, `for_reply`), and the draft block (`DRAFTED_TEMPLATES`, `_streams_replies`, `_history_size`, speculative constants, `_start_draft`, `_start_interim_draft`, `_interim_slot_blocks`, `_speculative_draft`, `_open_draft`, `_take_draft`, `_drop_draft`). `turn_graph.py` imports the names back; `draft_runtime` imports only lower layers (`turn_runtime`, `turn_judge`, `reply_draft`, `reply_planner`, session/foundation), never `turn_graph`.

**Tech Stack:** Python 3.12, pytest (full suite + simulator as behavior oracle), ruff/mypy/lint-imports.

**Design source:** `docs/plans/2026-12-11-fakeyou-v2-voice-engine-blueprint.md` §3/§5; previous slice `docs/plans/2026-12-11-conversation-engine-extraction-plan.md`.

## File map

- Create: `src/fakeyou/conversation/draft_runtime.py` — moved planning + draft glue.
- Modify: `src/fakeyou/conversation/turn_graph.py` — delete moved chunks, import names back.
- No test changes expected: existing imports through `turn_graph` keep working via imports in the module.

### Task 1: Extract draft runtime

**Files:**
- Create: `src/fakeyou/conversation/draft_runtime.py`
- Modify: `src/fakeyou/conversation/turn_graph.py`

- [ ] **Step 1: Snapshot the move boundaries**

Run: `grep -n "^def _turn_responder\|^def reading_of\|^async def with_evidence\|^DRAFTED_TEMPLATES\|^class Farewell" src/fakeyou/conversation/turn_graph.py`
Expected (line numbers may shift by a few): `_turn_responder` ≈ 473, `reading_of` ≈ 546, `with_evidence` ≈ 670 (stays), `DRAFTED_TEMPLATES` ≈ 834, `Farewell` ≈ 977 (stays).

- [ ] **Step 2: Cut the three chunks into the new module verbatim**

Chunk A: `_turn_responder` through its end (next top-level def). Chunk B: `reading_of` through `for_reply` (ends before `with_evidence`). Chunk C: `DRAFTED_TEMPLATES` through `_drop_draft` (ends before `@dataclass class Farewell`). New module imports: copy `turn_graph.py`'s import block, then let ruff prune unused; add `TurnContext`/`TurnGraphState` imports from `fakeyou.conversation.turn_runtime` (already present via the copied block if it lists them — `turn_graph` imports them from there, verify no duplicate).

- [ ] **Step 3: Import back in turn_graph**

Import every moved name still referenced by the remainder (compute by word search): expected `_turn_responder`, `reading_of` (if referenced), `for_reply` (used by `_admit_final` flow), `failed_look_note` (used by `with_evidence`), `_start_draft`, `_start_interim_draft` (used by refresh node), `_take_draft`, `_drop_draft`, `_history_size` (used by `_take_draft` internally — check), `SPECULATIVE_READING`/`INTERIM_DRAFT_MIN_WORDS` (used by refresh/draft functions), `_streams_replies`, `_speculative_draft` (used by `_interim_slot_blocks` internally — check), `plan_for`/`plan_notes`/`language_note` (only if referenced outside the moved chunks). No `__all__` additions: no external importer references these from `turn_graph` today (verify by grep before assuming).

- [ ] **Step 4: Verify no behavior change**

Run: `uv run --no-sync pytest tests/test_turn_graph.py tests/test_turn_graph_draft.py tests/test_turn_graph_speech.py tests/test_actor_early_commit.py tests/test_actor_judge_barge_in.py tests/test_participation.py tests/test_participation_authority.py -q`
Expected: all green, zero test edits.

Run: `uv run --no-sync ruff check . && uv run --no-sync ruff format --check . && uv run --no-sync mypy && uv run --no-sync lint-imports && uv run --no-sync deptry .`
Expected: all clean.

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/conversation/draft_runtime.py src/fakeyou/conversation/turn_graph.py
git commit -m "refactor(turns): extract draft runtime glue"
```

### Task 2: Full verification

- [ ] **Step 1: Full suite**

Run: `uv run --no-sync pytest -q`
Expected: all green (145 skipped env-gated as baseline)

- [ ] **Step 2: Simulator suite**

Run: `docker run --rm -e SIMULATOR_PROVIDERS=replay -e SIMULATOR_ARTIFACT_DIR=/artifacts -v "$PWD/evals/fixtures/simulator/cassettes:/workspace/evals/fixtures/simulator/cassettes" -v "$PWD/src:/workspace/src:ro" -v "$PWD/evals:/workspace/evals:ro" -v "$PWD/tests:/workspace/tests:ro" -v "$PWD/conftest.py:/workspace/conftest.py:ro" -v "$PWD/pyproject.toml:/workspace/pyproject.toml:ro" -v /tmp/sim-draft-runtime:/artifacts fakeyou-test:local uv run --no-sync pytest -m simulator evals/test_meeting_simulator_eval.py -q`
Expected: 9 passed

## Self-review notes

- Behavior preservation is the whole point: no logic edits during the move; test changes required by the extraction are defects in the move and fixed in the move.
- Later slices (not this plan): delivery-adjacent remainder of `turn_graph.py` (speak reply assembly), then the two-tier admission flip gated on shadow agreement data from live sessions.

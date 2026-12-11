# Two-Tier Admission (Default-Off) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use galyarder-framework:subagent-driven-development (recommended) or galyarder-framework:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Implement the fast-path admission bypass behind a default-off settings flag, so enabling it later requires only the live shadow-agreement measurement plus a config change — no further code work.

**Architecture:** `ConversationSettings.fast_path_admission` (default False) threads through `TurnGeneration` → `ActorWiring` → `FloorActor`, exposed on the turn runtime like `participation_level` (getattr with False default for fakes). In `_participate`, when the flag is on and the existing shadow classifier (`fast_path_speak`: addressed by name, twin not speaking, floor not busy at the flip site, and no evidence, state-question, or owner-claim markers) passes, admission short-circuits: a synthetic speak decision (source `fast_path`, new `DecisionSource` literal) replaces the judge call; the synthetic verdict records a planned turn via `reading_of(verdict)` in `_admit_final`, and the speech gate remains the speaking authority. Flag off (default, and in the simulator snapshot) preserves today's behavior exactly, including shadow journaling; flipped rows journal `judge_speak=None, agree=None` so agreement analysis only ever reads true shadow rows.

**Tech Stack:** Python 3.12, pytest (turn-graph family + full suite + simulator as oracles), ruff/mypy/lint-imports.

**Design source:** `docs/plans/2026-12-11-fakeyou-v2-voice-engine-blueprint.md` §3.1 (two-tier decision), §8 decision 4 (founder approved direction 2026-12-11; flip remains gated on live shadow agreement data).

## File map

- Modify: `src/fakeyou/config/settings.py` — `ConversationSettings.fast_path_admission`.
- Modify: `src/fakeyou/conversation/meeting_turns.py` — `TurnGeneration` field + wiring pass.
- Modify: `src/fakeyou/conversation/actor.py` — `ActorWiring` field + `FloorActor` attribute.
- Modify: `src/fakeyou/orchestration/assembly.py` — settings → generation pass.
- Modify: `src/fakeyou/conversation/participation_graph.py` — `DecisionSource` gains `"fast_path"`.
- Modify: `src/fakeyou/conversation/participation_runtime.py` — flip in `_participate`.
- Modify: `.env.example`, `tests/fixtures/env_migration_d9.json`, `tests/test_config.py` (frozen leaf count 233→234), `evals/fixtures/simulator/cassettes/settings.json` (`"fast_path_admission": false`).
- Test: `tests/_turn_context.py` (fake flag field), `tests/test_turn_graph_draft.py` (flip pins).

### Task 1: Settings flag plumbing (default off, zero behavior change)

**Files:**
- Modify: `src/fakeyou/config/settings.py` (`ConversationSettings`, after `speculative_interim_replies`)
- Modify: `src/fakeyou/conversation/meeting_turns.py` (`TurnGeneration`, `ActorWiring` construction)
- Modify: `src/fakeyou/conversation/actor.py` (`ActorWiring`, `FloorActor.__init__`)
- Modify: `src/fakeyou/orchestration/assembly.py` (`TurnGeneration(...)` construction)
- Modify: `.env.example`, `tests/fixtures/env_migration_d9.json`, `tests/test_config.py`, `evals/fixtures/simulator/cassettes/settings.json`

- [ ] **Step 1: Write the failing test**

In `tests/test_turn_graph_draft.py` (harness `runtime()`):

```python
async def test_fast_admission_skips_the_judge_when_enabled() -> None:
    journal, model = Journal(), Model()
    context = runtime(judged("stay_silent"), journal, model)
    context.fast_path_admission = True
    graph = build_turn_graph()

    await graph.run(final_input(), context=context)
    await context.start_pending()
    if context.drafts is not None:
        await context.drafts.close()

    assert isinstance(context.speaker, Speaker)
    assert context.speaker.utterances == [TWIN_REPLY]
    rows = [fields for name, fields in journal.rows if name == "fast_path_decided"]
    assert rows and rows[0]["fast_speak"] is True
    assert rows[0]["judge_speak"] is None
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run --no-sync pytest tests/test_turn_graph_draft.py -q -k fast_admission`
Expected: FAIL (judge decides silent → no utterance; or AttributeError setting the flag field)

- [ ] **Step 3: Write minimal implementation**

Settings field `fast_path_admission: bool = False` after `speculative_interim_replies`; thread through `TurnGeneration` (default from `DEFAULTS.conversation.fast_path_admission`), `ActorWiring` (default False), `FloorActor` (`self.fast_path_admission = wiring.fast_path_admission`), assembly pass-through. `.env.example` line `FAKEYOU_CONVERSATION__FAST_PATH_ADMISSION=false`. Migration fixture `"FAKEYOU_CONVERSATION__FAST_PATH_ADMISSION": "keep"`. Frozen leaf count 233→234 in `tests/test_config.py` (both spots). Snapshot JSON: add `"fast_path_admission": false` to `conversation` (sorted keys).

Test fake: `TurnTestContext` gains `fast_path_admission: bool = False`.

- [ ] **Step 4: Run test to verify it passes**

Run: `uv run --no-sync pytest tests/test_turn_graph_draft.py tests/test_config.py -q`
Expected: PASS for config pins; fast-admission pin still FAILs (flip not yet implemented) — that is Task 2's red.

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/config/settings.py src/fakeyou/conversation/meeting_turns.py src/fakeyou/conversation/actor.py src/fakeyou/orchestration/assembly.py src/fakeyou/conversation/turn_graph.py tests/_turn_context.py tests/test_config.py tests/fixtures/env_migration_d9.json .env.example evals/fixtures/simulator/cassettes/settings.json
git commit -m "feat(settings): fast-path admission flag, default off"
```

### Task 2: Admission flip in _participate

**Files:**
- Modify: `src/fakeyou/conversation/participation_graph.py` (`DecisionSource` literal)
- Modify: `src/fakeyou/conversation/participation_runtime.py` (`_participate`)
- Test: `tests/test_turn_graph_draft.py`

- [ ] **Step 1: Write the failing tests**

In the Task 1 pin the judge must remain uncalled when flipped: assert the scripted judge saw no windows (`judge.windows == []` via the harness judge — adapt to whichever judge double `runtime()` uses; if it does not expose windows, assert via the shadow row `judge_speak is None` plus utterance present). Add the deferral pin: evidence-marker text (`twin, what color is my shirt?` via `final_input(text)`) with flag on still calls the judge (shadow row `judge_speak` is a bool, decision from judge).

- [ ] **Step 2: Run tests to verify they fail**

Run: `uv run --no-sync pytest tests/test_turn_graph_draft.py -q -k fast`
Expected: FAIL (flip pin: no utterance)

- [ ] **Step 3: Write minimal implementation**

In `_participate`, after `_start_draft` and before the judge `participate()` call:

```python
fast = (
    window is not None
    and bool(getattr(runtime, "fast_path_admission", False))
    and fast_path_speak(
        window.latest.text,
        names_twin=window.names_twin,
        twin_speaking=window.twin_speaking,
    )
)
if fast:
    decision = ParticipationDecision(
        decision="speak", confidence=1.0, reason_code="fast_path", addressee="twin"
    )
    result = {"last_participation": decision, "decision_source": "fast_path"}
    runtime.journal.record(
        "fast_path_decided",
        source="agent",
        fast_speak=True,
        judge_speak=None,
        agree=None,
    )
else:
    result = await participate(...)
    ... existing shadow journaling ...
```

Structure the existing try/finally so `admitted` derives from `result["last_participation"]` identically in both branches; draft drop on non-admission unchanged. `DecisionSource` gains `"fast_path"`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run --no-sync pytest tests/test_turn_graph_draft.py tests/test_turn_graph.py tests/test_participation.py tests/test_participation_authority.py tests/test_fast_path.py -q`
Expected: PASS (flip pin, deferral pin, existing shadow pins unchanged when flag off/absent)

- [ ] **Step 5: Commit**

```bash
git add src/fakeyou/conversation/participation_graph.py src/fakeyou/conversation/participation_runtime.py tests/test_turn_graph_draft.py
git commit -m "feat(turns): fast-path admission behind the settings flag"
```

### Task 3: Full verification

- [ ] **Step 1: Gate set**

Run: `uv run --no-sync ruff check . && uv run --no-sync ruff format --check . && uv run --no-sync mypy && uv run --no-sync lint-imports && uv run --no-sync deptry . && uv run --no-sync pytest -q`
Expected: all green

- [ ] **Step 2: Simulator suite**

Run: `docker run --rm -e SIMULATOR_PROVIDERS=replay -e SIMULATOR_ARTIFACT_DIR=/artifacts -v "$PWD/evals/fixtures/simulator/cassettes:/workspace/evals/fixtures/simulator/cassettes" -v "$PWD/src:/workspace/src:ro" -v "$PWD/evals:/workspace/evals:ro" -v "$PWD/tests:/workspace/tests:ro" -v "$PWD/conftest.py:/workspace/conftest.py:ro" -v "$PWD/pyproject.toml:/workspace/pyproject.toml:ro" -v /tmp/sim-two-tier:/artifacts fakeyou-test:local uv run --no-sync pytest -m simulator evals/test_meeting_simulator_eval.py -q`
Expected: 9 passed (snapshot keeps the flag false; replay patterns unchanged)

## Self-review notes

- Flag-off is the shipped default everywhere in this slice (settings default, test fake default, simulator snapshot explicit false): behavior is bit-identical until a live session measures shadow agreement and someone flips the env.
- The flip reuses the exact shadow classifier function, so live agreement data maps 1:1 onto the flipped path's criteria.
- Later slices (not this plan): enablement decision from live agreement data; remaining graph wiring decomposition if still warranted.

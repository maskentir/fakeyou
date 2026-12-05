import json
from pathlib import Path
from typing import Any

import pytest

from evals._decision_lineage import load_dataset, load_split
from evals._lineage_classifier import ReplayProvider, load_plan, pilot_scope, replay_report
from evals._lineage_live import file_digest
from evals._lineage_postmortem import (
    PairTrace,
    candidate_traces,
    load_manifest,
    pair_traces,
    verify_artifacts,
)

FIXTURES = Path(__file__).parent / "fixtures"
RECORD = FIXTURES / "lineage-frozen-1"
PLAN = FIXTURES / "decision-lineage-frozen.json"


@pytest.fixture(scope="module")
def committed() -> Any:
    return json.loads((RECORD / "replay-report.json").read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def traces() -> tuple[PairTrace, ...]:
    plan = load_plan(PLAN)
    pairs, calls = pilot_scope(
        load_dataset(RECORD / "dataset.json"), plan, load_split(RECORD / "split.json")
    )
    provider = ReplayProvider.load(RECORD / "cassette.jsonl")
    return pair_traces(pairs, candidate_traces(calls, provider, plan.model))


def test_the_record_holds_the_exact_approved_inputs() -> None:
    manifest = load_manifest(RECORD)
    status = verify_artifacts(manifest, RECORD)
    execution = manifest.execution

    assert status["cassette"]["committed"] == "verified"
    assert status["original_report"]["committed"] == "verified"
    assert file_digest(PLAN) == execution["plan_sha256"]
    assert file_digest(RECORD / "dataset.json") == execution["dataset_sha256"]
    assert file_digest(RECORD / "split.json") == execution["split_sha256"]
    assert (execution["attempts"], execution["failed_attempts"]) == (39, 0)


def test_the_committed_cassette_replays_to_the_committed_report(committed: Any) -> None:
    report = replay_report(
        load_dataset(RECORD / "dataset.json"),
        load_plan(PLAN),
        ReplayProvider.load(RECORD / "cassette.jsonl"),
        split=load_split(RECORD / "split.json"),
    )

    assert json.loads(json.dumps(report)) == committed


def test_the_gate_failed_on_none_recall_and_abstention(committed: Any) -> None:
    assert committed["gate_failures"] == [
        "no_established_relationship recall 0.6 < 0.8",
        "abstention recall 0.700",
    ]
    assert committed["approval_resolutions"] == 0
    assert committed["temporal_violations"] == 0
    assert committed["invalid_evidence_answers"] == 0


def test_every_missed_none_pair_was_never_presented(traces: tuple[PairTrace, ...]) -> None:
    missed = {
        trace.resolved.pair.id
        for trace in traces
        if trace.resolved.pair.label == "no_established_relationship"
        and trace.raw_label != "no_established_relationship"
    }
    unpresented = {trace.resolved.pair.id for trace in traces if trace.stage == "retrieval_miss"}

    assert missed == {"pair-069", "pair-073", "pair-075", "pair-077"}
    assert missed <= unpresented


def test_the_model_errs_only_on_three_ambiguous_on_call_claims(
    traces: tuple[PairTrace, ...],
) -> None:
    wrong = {
        trace.resolved.pair.id: trace.raw_label
        for trace in traces
        if trace.stage == "presented" and trace.raw_label != trace.resolved.pair.label
    }

    assert wrong == {
        "pair-026": "related_discussion",
        "pair-027": "potential_supersession",
        "pair-028": "related_discussion",
    }

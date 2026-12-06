import json
from pathlib import Path

from evals._decision_lineage import (
    authoring_report,
    load_dataset,
    load_embeddings,
    load_split,
)
from evals._lineage_classifier import ReplayProvider, load_plan, replay_report

FIXTURES = Path(__file__).parent / "fixtures"
DATASET = FIXTURES / "decision-lineage-heldout-cross-model.json"
SPLIT = FIXTURES / "decision-lineage-heldout-cross-model-split.json"
REVIEW = FIXTURES / "lineage-heldout-cross-model" / "authoring" / "review"


def test_the_cross_model_set_passes_intake_with_its_own_status() -> None:
    dataset = load_dataset(DATASET)
    report = authoring_report(dataset, load_split(SPLIT), load_dataset(), load_embeddings())

    assert dataset.benchmark_status == (
        "synthetic / cross-model-author / held-out evaluation benchmark"
    )
    assert report["issues"] == {}
    assert report["embeddings_missing"] == 0
    assert len(dataset.pairs) == 105


def test_every_gold_label_is_the_blind_reviewers_and_every_ruling_is_recorded() -> None:
    dataset = load_dataset(DATASET)
    key = json.loads((REVIEW / "blind-key.json").read_text(encoding="utf-8"))
    filled = json.loads((REVIEW / "annotation-filled.json").read_text(encoding="utf-8"))
    pair_of = key["pairs"]
    reviewer = {pair_of[entry["blind_id"]]: entry["label"] for entry in filled["annotations"]}
    rulings = {path.stem for path in (REVIEW / "owner-rulings").glob("ho-*.json")}

    assert {pair.id: pair.label for pair in dataset.pairs} == reviewer
    assert {item.pair_id for item in dataset.label_corrections} == rulings
    assert len(rulings) == 35


def test_the_gate_run_replays_to_its_committed_failure() -> None:
    record = FIXTURES / "lineage-heldout-cross-model" / "run-1"
    report = replay_report(
        load_dataset(DATASET),
        load_plan(FIXTURES / "decision-lineage-heldout-cross-model-run.json"),
        ReplayProvider.load(record / "cassette.jsonl"),
        split=load_split(SPLIT),
    )
    committed = json.loads((record / "replay-report.json").read_text(encoding="utf-8"))

    assert json.loads(json.dumps(report, sort_keys=True)) == committed
    pipeline = report["pipeline"]
    assert isinstance(pipeline, dict)
    assert pipeline["calls"] == 93
    assert report["gate_failures"] == [
        "potential_supersession precision 0.8571428571428571 < 0.9",
        "no_established_relationship precision 0.7777777777777778 < 0.8",
        "no_established_relationship recall 0.6363636363636364 < 0.8",
        "relationship false positive rate 0.364 > 0.05",
        "evidence selection sufficiency 0.500 < 0.9",
    ]

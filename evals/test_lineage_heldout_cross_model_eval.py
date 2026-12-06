import json
from pathlib import Path

from evals._decision_lineage import (
    authoring_report,
    load_dataset,
    load_embeddings,
    load_split,
)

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

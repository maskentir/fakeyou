import json
from pathlib import Path
from typing import Any

import pytest

from evals import _decision_lineage, _lineage_classifier, _lineage_live
from evals._decision_lineage import (
    LineageDataset,
    LineageSplit,
    SplitTopic,
    authoring_report,
    load_dataset,
    load_embeddings,
    load_split,
)
from evals._lineage_live import file_digest

FIXTURES = Path(__file__).parent / "fixtures"
RECORD = FIXTURES / "lineage-pilot-5"
HELD_OUT = "synthetic / independent-author / held-out evaluation benchmark"


@pytest.fixture(scope="module")
def reference() -> LineageDataset:
    return load_dataset()


def held_out(dataset: LineageDataset) -> LineageDataset:
    return LineageDataset.model_validate({**dataset.model_dump(), "benchmark_status": HELD_OUT})


def without_topic(split: LineageSplit, name: str) -> LineageSplit:
    topics = {key: topic for key, topic in split.topics.items() if key != name}
    return split.model_copy(update={"topics": topics})


def test_the_reference_benchmark_checks_clean_apart_from_its_known_quarantine(
    reference: LineageDataset,
) -> None:
    report: Any = authoring_report(reference, load_split(), reference, load_embeddings())

    assert report["issues"] == {"quarantined_pairs": ["pair-021", "pair-089"]}
    assert report["embeddings_missing"] == 0


def test_an_independent_held_out_set_must_not_copy_reference_claims(
    reference: LineageDataset,
) -> None:
    copied = held_out(reference)

    report: Any = authoring_report(copied, load_split(), reference, load_embeddings())

    assert copied.benchmark_status == HELD_OUT
    assert "hiring is frozen for q4." in report["issues"]["claims_copied_from_reference_benchmark"]


def test_every_claim_needs_exactly_one_known_topic(reference: LineageDataset) -> None:
    split = load_split()
    name, topic = next(iter(split.topics.items()))
    stray = SplitTopic(partition="development", claims=("nobody-wrote-this",))
    broken = without_topic(split, name).model_copy(
        update={"topics": {**without_topic(split, name).topics, "stray": stray}}
    )

    report: Any = authoring_report(reference, broken, reference, load_embeddings())

    assert report["issues"]["claims_without_topic"] == sorted(topic.claims)
    assert report["issues"]["topic_claims_not_in_dataset"] == ["nobody-wrote-this"]
    assert "partitions" not in report


def test_the_check_command_lists_schema_problems_instead_of_raising(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    document = json.loads((FIXTURES / "decision-lineage-pairs.json").read_text("utf-8"))
    document["benchmark_status"] = "labelled by vibes"
    authored = tmp_path / "authored.json"
    authored.write_text(json.dumps(document), encoding="utf-8")

    code = _decision_lineage.main(["--dataset", str(authored), "check"])
    report: Any = json.loads(capsys.readouterr().out)

    assert code == 1
    assert [failure["at"] for failure in report["invalid"]] == ["benchmark_status"]


def test_the_classifier_replays_a_record_through_its_own_split(
    capsys: pytest.CaptureFixture[str],
) -> None:
    code = _lineage_classifier.main(
        [
            "--dataset",
            str(RECORD / "dataset.json"),
            "--split",
            str(RECORD / "split.json"),
            "--plan",
            str(FIXTURES / "decision-lineage-pilot-5.json"),
            "replay",
            "--cassette",
            str(RECORD / "cassette.jsonl"),
        ]
    )

    committed = json.loads((RECORD / "replay-report.json").read_text("utf-8"))
    assert code == 0
    assert json.loads(capsys.readouterr().out) == committed


def test_preflight_and_approval_bind_the_split_that_is_passed(tmp_path: Path) -> None:
    split = tmp_path / "split.json"
    split.write_text((RECORD / "split.json").read_text("utf-8") + "\n", encoding="utf-8")
    plan = FIXTURES / "decision-lineage-pilot-5.json"

    inputs = _lineage_live.observe_inputs(plan, RECORD / "dataset.json", split)

    assert inputs.split_sha256 == file_digest(split)
    assert inputs.split_sha256 != file_digest(RECORD / "split.json")

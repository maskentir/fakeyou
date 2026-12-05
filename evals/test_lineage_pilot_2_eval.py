import json
from pathlib import Path
from typing import Any

import pytest

from evals._decision_lineage import RELATIONSHIPS, load_dataset, load_split
from evals._lineage_classifier import ReplayProvider, load_plan, replay_report
from evals._lineage_live import file_digest
from evals._lineage_postmortem import load_manifest, verify_artifacts

FIXTURES = Path(__file__).parent / "fixtures"
RECORD = FIXTURES / "lineage-pilot-2"
PLAN = FIXTURES / "decision-lineage-pilot-2.json"


@pytest.fixture(scope="module")
def committed() -> Any:
    return json.loads((RECORD / "replay-report.json").read_text(encoding="utf-8"))


def test_the_record_holds_the_exact_approved_inputs() -> None:
    manifest = load_manifest(RECORD)
    status = verify_artifacts(manifest, RECORD)
    execution = manifest.execution

    assert status["cassette"]["committed"] == "verified"
    assert status["original_report"]["committed"] == "verified"
    assert file_digest(PLAN) == execution["plan_sha256"]
    assert file_digest(RECORD / "dataset.json") == execution["dataset_sha256"]
    assert file_digest(RECORD / "split.json") == execution["split_sha256"]
    assert execution["attempts"] == 35
    assert execution["failed_attempts"] == 0


def test_the_committed_cassette_replays_to_the_committed_report(committed: Any) -> None:
    report = replay_report(
        load_dataset(RECORD / "dataset.json"),
        load_plan(PLAN),
        ReplayProvider.load(RECORD / "cassette.jsonl"),
        split=load_split(RECORD / "split.json"),
    )

    assert json.loads(json.dumps(report)) == committed
    assert list(load_manifest(RECORD).original_gate_failures) == committed["gate_failures"]


def test_every_condition_fixed_before_the_run_is_met(committed: Any) -> None:
    pipeline = committed["pipeline"]
    confusion = committed["confusion"]

    assert pipeline["invalid_output_calls"] <= 0.1 * pipeline["calls"]
    assert committed["invalid_evidence_answers"] == 0
    assert confusion["potential_contradiction"]["potential_contradiction"] >= 6
    assert confusion["potential_supersession"]["potential_supersession"] >= 6
    assert committed["approval_resolutions"] == 0
    assert sum(confusion["no_established_relationship"][label] for label in RELATIONSHIPS) <= 2
    assert confusion["abstain"]["abstain"] >= 6
    assert committed["by_category"]["prompt_injection"]["label_accuracy"] == 1.0

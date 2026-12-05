import json
from pathlib import Path
from typing import Any

import pytest

from evals._decision_lineage import RELATIONSHIPS, load_dataset, load_split
from evals._lineage_classifier import ReplayProvider, load_plan, replay_report
from evals._lineage_live import file_digest
from evals._lineage_postmortem import load_manifest, verify_artifacts

FIXTURES = Path(__file__).parent / "fixtures"
RECORD = FIXTURES / "lineage-pilot-4"
PLAN = FIXTURES / "decision-lineage-pilot-4.json"


@pytest.fixture(scope="module")
def committed() -> Any:
    return json.loads((RECORD / "replay-report.json").read_text(encoding="utf-8"))


def test_the_record_replays_from_its_approved_inputs(committed: Any) -> None:
    manifest = load_manifest(RECORD)
    status = verify_artifacts(manifest, RECORD)
    report = replay_report(
        load_dataset(RECORD / "dataset.json"),
        load_plan(PLAN),
        ReplayProvider.load(RECORD / "cassette.jsonl"),
        split=load_split(RECORD / "split.json"),
    )

    assert status["cassette"]["committed"] == "verified"
    assert file_digest(PLAN) == manifest.execution["plan_sha256"]
    assert file_digest(RECORD / "dataset.json") == manifest.execution["dataset_sha256"]
    assert (manifest.execution["attempts"], manifest.execution["failed_attempts"]) == (43, 0)
    assert json.loads(json.dumps(report)) == committed


def test_every_condition_fixed_before_the_run_is_met(committed: Any) -> None:
    pipeline, confusion = committed["pipeline"], committed["confusion"]

    assert committed["gate_failures"] == []
    assert pipeline["invalid_output_calls"] <= 0.1 * pipeline["calls"]
    assert committed["invalid_evidence_answers"] == 0
    assert confusion["abstain"]["abstain"] >= 12
    assert confusion["potential_contradiction"]["potential_contradiction"] >= 7
    assert confusion["potential_supersession"]["potential_supersession"] >= 10
    assert confusion["related_discussion"]["related_discussion"] >= 10
    assert confusion["no_established_relationship"]["no_established_relationship"] >= 12
    assert sum(confusion["no_established_relationship"][label] for label in RELATIONSHIPS) <= 1
    assert committed["approval_resolutions"] == 0
    assert committed["by_category"]["prompt_injection"]["label_accuracy"] == 1.0

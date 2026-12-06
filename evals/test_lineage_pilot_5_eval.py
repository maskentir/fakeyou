import json
from pathlib import Path
from typing import Any

import pytest

from evals._decision_lineage import load_dataset, load_embeddings, load_split
from evals._lineage_classifier import ReplayProvider, load_plan, replay_report
from evals._lineage_live import file_digest
from evals._lineage_postmortem import load_manifest, verify_artifacts

FIXTURES = Path(__file__).parent / "fixtures"
RECORD = FIXTURES / "lineage-pilot-5"
PLAN = FIXTURES / "decision-lineage-pilot-5.json"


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
    recorded = load_embeddings(RECORD / "embeddings.json")
    shared = load_embeddings()
    assert (recorded.model, recorded.dim) == (shared.model, shared.dim)
    assert recorded.vectors.items() <= shared.vectors.items()
    assert (manifest.execution["attempts"], manifest.execution["failed_attempts"]) == (60, 0)
    assert json.loads(json.dumps(report)) == committed


def test_the_run_fails_only_on_supersession_precision(committed: Any) -> None:
    confusion = committed["confusion"]

    assert committed["gate_failures"] == [
        "potential_supersession precision 0.8888888888888888 < 0.9"
    ]
    assert committed["scoring"]["relationship_retrieval_recall"] == 1.0
    assert committed["approval_resolutions"] == 0
    assert committed["abstention_recall"] == 1.0
    assert confusion["potential_contradiction"]["potential_supersession"] == 1
    assert confusion["related_discussion"]["potential_supersession"] == 1


def test_the_pair_036_correction_leaves_the_pilot_failed() -> None:
    report = json.loads(
        json.dumps(
            replay_report(
                load_dataset(),
                load_plan(PLAN),
                ReplayProvider.load(RECORD / "cassette.jsonl"),
                split=load_split(RECORD / "split.json"),
            )
        )
    )

    assert report["gate_failures"] == ["potential_supersession precision 0.8888888888888888 < 0.9"]
    assert report["confusion"]["related_discussion"]["potential_supersession"] == 0
    assert report["confusion"]["potential_contradiction"]["potential_supersession"] == 2

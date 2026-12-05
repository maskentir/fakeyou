import json
from pathlib import Path
from typing import Any

import pytest

from evals._decision_lineage import load_dataset, load_split
from evals._lineage_classifier import ReplayProvider, load_plan, pilot_scope, replay_report
from evals._lineage_live import file_digest
from evals._lineage_postmortem import candidate_traces, load_manifest, pair_traces, verify_artifacts

FIXTURES = Path(__file__).parent / "fixtures"
VERSIONS = ("v2", "v3")
NEW_VAGUE = {"pair-148", "pair-149", "pair-151", "pair-154", "pair-157"}


def record(version: str) -> Path:
    return FIXTURES / f"lineage-pilot-3-{version}"


def plan_path(version: str) -> Path:
    return FIXTURES / f"decision-lineage-pilot-3-{version}.json"


def committed(version: str) -> Any:
    return json.loads((record(version) / "replay-report.json").read_text(encoding="utf-8"))


def final_labels(version: str) -> dict[str, str]:
    folder = record(version)
    plan = load_plan(plan_path(version))
    pairs, calls = pilot_scope(
        load_dataset(folder / "dataset.json"), plan, load_split(folder / "split.json")
    )
    provider = ReplayProvider.load(folder / "cassette.jsonl")
    return {
        trace.resolved.pair.id: trace.raw_label or "abstain"
        for trace in pair_traces(pairs, candidate_traces(calls, provider, plan.model))
    }


def errors(version: str) -> dict[str, str]:
    gold = {pair.id: pair.label for pair in load_dataset(record(version) / "dataset.json").pairs}
    return {pair: label for pair, label in final_labels(version).items() if gold[pair] != label}


@pytest.mark.parametrize("version", VERSIONS)
def test_each_record_holds_its_approved_inputs_and_replays(version: str) -> None:
    folder = record(version)
    manifest = load_manifest(folder)
    status = verify_artifacts(manifest, folder)
    report = replay_report(
        load_dataset(folder / "dataset.json"),
        load_plan(plan_path(version)),
        ReplayProvider.load(folder / "cassette.jsonl"),
        split=load_split(folder / "split.json"),
    )

    assert status["cassette"]["committed"] == "verified"
    assert file_digest(plan_path(version)) == manifest.execution["plan_sha256"]
    assert file_digest(folder / "dataset.json") == manifest.execution["dataset_sha256"]
    assert (manifest.execution["attempts"], manifest.execution["failed_attempts"]) == (43, 0)
    assert json.loads(json.dumps(report)) == committed(version)


def test_both_prompts_abstain_on_every_new_vague_pair() -> None:
    for version in VERSIONS:
        labels = final_labels(version)
        assert {labels[pair] for pair in NEW_VAGUE} == {"abstain"}


def test_v2_misses_only_the_two_caching_abstentions() -> None:
    assert errors("v2") == {"pair-060": "related_discussion", "pair-061": "related_discussion"}


def test_v3_fixes_abstention_but_lets_an_approval_claim_supersede() -> None:
    report = committed("v3")

    assert report["confusion"]["abstain"]["abstain"] == 14
    assert errors("v3") == {"pair-136": "potential_supersession"}
    assert report["approval_resolutions"] == 1
    assert report["gate_failures"] == ["approval_resolutions 1 > 0"]

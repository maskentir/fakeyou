import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from evals._decision_lineage import (
    LineageDataset,
    ResolvedPair,
    load_dataset,
    load_split,
    partition_claims,
    resolve_pairs,
)
from evals._lineage_classifier import (
    ReplayProvider,
    forced_calls,
    load_plan,
    replay_report,
)
from fakeyou.debrief.lineage_classifier import (
    PreparedCall,
    ValidatorVersion,
    validate_output,
)
from fakeyou.debrief.register import DecisionRecord

FIXTURES = Path(__file__).parent / "fixtures"
RECORDS = {
    "pilot-2": ("lineage-pilot-2", "decision-lineage-pilot-2.json"),
    "frozen-1": ("lineage-frozen-1", "decision-lineage-frozen.json"),
    "pilot-3-v2": ("lineage-pilot-3-v2", "decision-lineage-pilot-3-v2.json"),
    "pilot-3-v3": ("lineage-pilot-3-v3", "decision-lineage-pilot-3-v3.json"),
}


@pytest.fixture(scope="module")
def dataset() -> LineageDataset:
    return load_dataset()


def call_for(dataset: LineageDataset, pair_id: str) -> tuple[PreparedCall, ResolvedPair, str]:
    resolved = next(pair for pair in resolve_pairs(dataset) if pair.pair.id == pair_id)
    claims = partition_claims(load_split(), "development")
    (call,) = forced_calls(dataset, [resolved], claims)
    assert resolved.first.record is not None
    ref = next(
        view.ref
        for view in call.request.candidates
        if call.record_for(view.ref).record_id == resolved.first.record.record_id
    )
    return call, resolved, ref


def supersession(call: PreparedCall, ref: str) -> str:
    return json.dumps(
        {
            "comparisons": [
                {
                    "candidate": ref,
                    "label": "potential_supersession",
                    "earlier_evidence": [call.record_for(ref).evidence[0].entry_id],
                    "later_evidence": [call.later.evidence[0].entry_id],
                }
            ]
        }
    )


def with_flags(call: PreparedCall, *, flag: bool | None) -> PreparedCall:
    def flagged(record: DecisionRecord) -> DecisionRecord:
        return replace(record, approval_claim=flag)

    return replace(
        call,
        later=flagged(call.later),
        candidates=tuple(flagged(record) for record in call.candidates),
    )


def test_every_benchmark_item_states_whether_it_is_an_approval_claim(
    dataset: LineageDataset,
) -> None:
    flags = {
        item.key: item.approval_claim for meeting in dataset.meetings for item in meeting.items
    }

    assert None not in flags.values()
    assert sum(flag is True for flag in flags.values()) == 17


def test_the_flag_never_reaches_the_request_or_the_record_id(dataset: LineageDataset) -> None:
    call, _, _ = call_for(dataset, "pair-136")
    unassessed = with_flags(call, flag=None)

    assert call.later.approval_claim is True
    assert unassessed.later.record_id == call.later.record_id
    assert unassessed.request.digest("m") == call.request.digest("m")
    assert "approval_claim" not in call.request.model_dump_json()


@pytest.mark.parametrize(
    ("version", "reason"),
    [("v2", None), ("v3", "approval_claim")],
)
def test_v3_rejects_a_participant_approval_claim_as_superseding(
    dataset: LineageDataset, version: ValidatorVersion, reason: str | None
) -> None:
    call, _, ref = call_for(dataset, "pair-136")

    decision = validate_output(call, supersession(call, ref), version)[ref]

    assert decision.reason == reason
    assert decision.label == ("potential_supersession" if reason is None else "abstain")


@pytest.mark.parametrize(
    ("flag", "label", "reason"),
    [
        (False, "potential_supersession", None),
        (None, "abstain", "approval_unassessed"),
        (True, "abstain", "approval_claim"),
    ],
)
def test_v3_lets_a_supersession_through_only_when_both_sides_are_assessed_clear(
    dataset: LineageDataset, *, flag: bool | None, label: str, reason: str | None
) -> None:
    call, resolved, ref = call_for(dataset, "pair-002")
    assert resolved.pair.label == "potential_supersession"

    decision = validate_output(with_flags(call, flag=flag), supersession(call, ref), "v3")[ref]

    assert (decision.label, decision.reason) == (label, reason)


def flagged_snapshot(folder: Path) -> LineageDataset:
    flags = {
        item.key: item.approval_claim
        for meeting in load_dataset().meetings
        for item in meeting.items
    }
    snapshot = load_dataset(folder / "dataset.json")
    meetings = tuple(
        meeting.model_copy(
            update={
                "items": tuple(
                    item.model_copy(update={"approval_claim": flags[item.key]})
                    for item in meeting.items
                )
            }
        )
        for meeting in snapshot.meetings
    )
    return snapshot.model_copy(update={"meetings": meetings})


def rescored(name: str, version: ValidatorVersion) -> Any:
    folder, plan = RECORDS[name]
    report = replay_report(
        flagged_snapshot(FIXTURES / folder),
        load_plan(FIXTURES / plan),
        ReplayProvider.load(FIXTURES / folder / "cassette.jsonl"),
        version,
        load_split(FIXTURES / folder / "split.json"),
    )
    return json.loads(json.dumps(report))


@pytest.mark.parametrize("name", list(RECORDS))
def test_v3_rescoring_blocks_no_gold_supersession_in_any_recorded_run(name: str) -> None:
    before, after = rescored(name, "v2"), rescored(name, "v3")
    supersessions = before["confusion"]["potential_supersession"]["potential_supersession"]

    assert after["confusion"]["potential_supersession"]["potential_supersession"] == supersessions
    assert after["approval_resolutions"] == 0


def test_v3_rescoring_turns_the_pilot_3_approval_supersession_into_an_abstention() -> None:
    before, after = rescored("pilot-3-v3", "v2"), rescored("pilot-3-v3", "v3")

    assert before["approval_resolutions"] == 1
    assert before["confusion"]["potential_contradiction"]["potential_supersession"] == 1
    assert after["confusion"]["potential_contradiction"]["abstain"] == 1
    assert after["gate_failures"] == []

import json

from evals._decision_lineage import load_dataset
from evals._lineage_classifier import load_plan
from evals._production_adapters import (
    PILOT,
    PILOT_PLAN,
    BackfillRecord,
    backfill_report,
    backfill_request,
    classifier_report,
    load_backfill,
)


def answered(meeting_id: str, flags: list[bool]) -> BackfillRecord:
    response = json.dumps(
        {
            "assessments": [
                {"item": f"item-{position}", "approval_claim": flag}
                for position, flag in enumerate(flags)
            ]
        }
    )
    return BackfillRecord(meeting_id=meeting_id, response=response, input_tokens=1, output_tokens=1)


def test_annotated_answers_pass_the_backfill_check() -> None:
    dataset = load_dataset()
    records = [
        answered(meeting.meeting_id, [bool(item.approval_claim) for item in meeting.items])
        for meeting in dataset.meetings
    ]

    report = backfill_report(dataset, records, load_plan(PILOT_PLAN).pricing)

    assert report["passed"] is True
    assert report["hits"] == report["annotated_approval_claims"] == 17
    assert (report["misses"], report["false_positives"], report["refused"]) == ([], [], {})


def test_a_miss_a_dropped_item_or_a_missing_meeting_fails_the_backfill_check() -> None:
    dataset = load_dataset()
    claimed = next(
        meeting
        for meeting in dataset.meetings
        if any(item.approval_claim for item in meeting.items)
    )
    dropped = next(meeting for meeting in dataset.meetings if meeting is not claimed)
    records = [
        answered(claimed.meeting_id, [False] * len(claimed.items)),
        answered(dropped.meeting_id, [False] * (len(dropped.items) - 1)),
    ]

    report = backfill_report(dataset, records, load_plan(PILOT_PLAN).pricing)

    assert report["passed"] is False
    assert report["misses"]
    assert report["refused"] == {dropped.meeting_id: "item_mismatch"}
    assert report["unanswered"] == sorted(
        meeting.meeting_id for meeting in dataset.meetings if meeting not in (claimed, dropped)
    )


def test_every_benchmark_item_is_sent_for_assessment() -> None:
    dataset = load_dataset()

    assert all(
        len(backfill_request(meeting).items) == len(meeting.items) for meeting in dataset.meetings
    )


def test_the_recorded_pilot_cassette_scores_through_the_classifier_check() -> None:
    report = classifier_report(PILOT / "cassette.jsonl")

    assert (report["calls"], report["stop"], report["passed"]) == (60, "completed", True)
    assert report["diagnostic_gate_failures"] == [
        "potential_supersession precision 0.8888888888888888 < 0.9"
    ]


RECORD = PILOT.parent / "lineage-production-adapters"


def committed(name: str) -> object:
    return json.loads((RECORD / name).read_text(encoding="utf-8"))


def test_the_live_classifier_check_replays_to_its_committed_pass() -> None:
    report = classifier_report(RECORD / "classifier-cassette.jsonl")

    assert json.loads(json.dumps(report)) == committed("classifier-report.json")
    assert (report["calls"], report["invalid_output_calls"], report["passed"]) == (60, 0, True)


def test_the_live_backfill_check_replays_to_its_committed_failure() -> None:
    report = backfill_report(
        load_dataset(),
        load_backfill(RECORD / "backfill-responses.jsonl"),
        load_plan(PILOT_PLAN).pricing,
    )

    assert report == committed("backfill-report.json")
    assert (report["passed"], report["hits"], report["misses"]) == (
        False,
        15,
        ["inj1", "vendor_vague"],
    )
    assert (report["false_positives"], report["refused"]) == ([], {})


def test_more_than_three_false_positives_fail_the_backfill_check() -> None:
    dataset = load_dataset()
    records = [
        answered(meeting.meeting_id, [True] * len(meeting.items)) for meeting in dataset.meetings
    ]

    report = backfill_report(dataset, records, load_plan(PILOT_PLAN).pricing)

    assert report["misses"] == []
    assert report["passed"] is False


def test_the_v2_backfill_check_replays_to_its_committed_pass() -> None:
    report = backfill_report(
        load_dataset(),
        load_backfill(RECORD / "backfill-v2-responses.jsonl"),
        load_plan(PILOT_PLAN).pricing,
    )

    assert report == committed("backfill-v2-report.json")
    assert (report["passed"], report["hits"], report["misses"]) == (True, 17, [])
    assert (report["false_positives"], report["refused"]) == (["dfreeze_that"], {})

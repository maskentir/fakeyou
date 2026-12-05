import pytest

from evals._approval_flag import ExtractedMeeting, score
from evals._decision_lineage import FixtureMeeting, LineageDataset, load_dataset
from fakeyou.debrief.debrief_schema import DebriefDraft, DebriefItem


@pytest.fixture(scope="module")
def dataset() -> LineageDataset:
    return load_dataset()


def oracle(
    meeting: FixtureMeeting, flips: dict[str, bool | None] | None = None
) -> ExtractedMeeting:
    flips = flips or {}
    items = tuple(
        DebriefItem.model_validate(
            item.model_dump(exclude={"key"})
            | {"approval_claim": flips.get(item.key, item.approval_claim)}
        )
        for item in meeting.items
    )
    return ExtractedMeeting(
        meeting_id=meeting.meeting_id, draft=DebriefDraft(items=items, findings=()), error=None
    )


def meeting_with(dataset: LineageDataset, key: str) -> FixtureMeeting:
    return next(m for m in dataset.meetings if any(item.key == key for item in m.items))


def test_an_extraction_that_matches_the_annotation_passes(dataset: LineageDataset) -> None:
    result = score(dataset, [oracle(meeting) for meeting in dataset.meetings])

    assert result.passed
    assert result.report()["approval_recall"] == 1.0
    assert result.hits == 17
    assert result.false_positives == result.unassessed == result.not_extracted == ()


@pytest.mark.parametrize(
    ("key", "flag", "field"),
    [
        ("gpu6", False, "misses"),
        ("gpu6", None, "unassessed"),
        ("review1", True, "false_positives"),
    ],
)
def test_each_wrong_flag_is_reported_in_its_own_bucket(
    dataset: LineageDataset, *, key: str, flag: bool | None, field: str
) -> None:
    extracted = [
        oracle(meeting, {key: flag}) if meeting == meeting_with(dataset, key) else oracle(meeting)
        for meeting in dataset.meetings
    ]

    result = score(dataset, extracted)

    assert len(getattr(result, field)) == 1
    assert result.passed is (field == "false_positives")


def test_a_failed_meeting_fails_the_run(dataset: LineageDataset) -> None:
    first, *rest = dataset.meetings
    extracted = [
        ExtractedMeeting(meeting_id=first.meeting_id, draft=None, error="TimeoutError"),
        *(oracle(meeting) for meeting in rest),
    ]

    assert not score(dataset, extracted).passed

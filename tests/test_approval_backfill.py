import json
from collections.abc import AsyncIterator, Callable
from pathlib import Path

import pytest

from fakeyou.config.settings import Settings
from fakeyou.debrief import debrief
from fakeyou.debrief.approval_backfill import (
    APPROVAL_SYSTEM_PROMPT,
    ApprovalBackfillRefused,
    ApprovalRequest,
    approval_request,
    approval_schema,
    backfill_approval_flags,
)
from fakeyou.debrief.debrief import APPROVAL_RULE, read_debrief
from fakeyou.debrief.debrief_schema import DebriefReport
from fakeyou.persistence.layout import MeetingDir
from tests.test_api_memory import MemoryHarness
from tests.test_decisions import FIRST, OWNER_APPROVAL_CLAIM, SECOND
from tests.test_lineage import EARLY, LATE, record_ids, seed
from tests.test_lineage_suggest import ScriptedModel, paths, postgres_versus_mysql, suggest


class ScriptedApproval:
    def __init__(
        self,
        *,
        raw: str | None = None,
        drop: int = 0,
        during: Callable[[], None] | None = None,
    ) -> None:
        self._raw = raw
        self._drop = drop
        self._during = during
        self.requests: list[ApprovalRequest] = []

    async def assess(self, request: ApprovalRequest) -> str:
        self.requests.append(request)
        if self._during is not None:
            self._during()
        if self._raw is not None:
            return self._raw
        assessments = [
            {"item": item.ref, "approval_claim": item.text == OWNER_APPROVAL_CLAIM}
            for item in request.items
        ]
        return json.dumps({"assessments": assessments[self._drop :]})


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[MemoryHarness]:
    harness = MemoryHarness(settings)
    try:
        seed(harness, FIRST, EARLY)
        seed(harness, SECOND, LATE)
        yield harness
    finally:
        await harness.aclose()


def record(api: MemoryHarness, meeting_id: str = FIRST) -> Path:
    return paths(api)(meeting_id)


def flags(report: DebriefReport) -> dict[str, bool | None]:
    return {item.text: item.approval_claim for item in report.items}


def items_without_flags(report: DebriefReport) -> list[dict[str, object]]:
    return [item.model_dump(exclude={"approval_claim"}) for item in report.items]


async def test_the_backfill_sets_only_the_flag_and_keeps_record_ids(api: MemoryHarness) -> None:
    before = read_debrief(record(api))
    ids = await record_ids(api)
    model = ScriptedApproval()

    outcome = await backfill_approval_flags(record(api), model)

    after = read_debrief(record(api))
    assert (outcome.status, outcome.assessed, outcome.flagged) == (
        "written",
        len(before.items),
        1,
    )
    assert items_without_flags(after) == items_without_flags(before)
    assert after.model_dump(exclude={"items"}) == before.model_dump(exclude={"items"})
    assert flags(after) == {item.text: item.text == OWNER_APPROVAL_CLAIM for item in before.items}
    assert await record_ids(api) == ids
    assert [request.system_prompt for request in model.requests] == [APPROVAL_SYSTEM_PROMPT]


async def test_a_second_run_makes_no_call(api: MemoryHarness) -> None:
    await backfill_approval_flags(record(api), ScriptedApproval())
    model = ScriptedApproval()

    outcome = await backfill_approval_flags(record(api), model)

    assert (outcome.status, model.requests) == ("complete", [])


async def test_items_that_already_carry_a_flag_are_neither_sent_nor_changed(
    api: MemoryHarness,
) -> None:
    report = read_debrief(record(api))
    first, *rest = report.items
    debrief.write_debrief(
        record(api),
        report.model_copy(
            update={"items": (first.model_copy(update={"approval_claim": True}), *rest)}
        ),
    )
    model = ScriptedApproval()

    outcome = await backfill_approval_flags(record(api), model)

    [request] = model.requests
    assert first.text not in {item.text for item in request.items}
    assert outcome.assessed == len(rest)
    assert read_debrief(record(api)).items[0].approval_claim is True


@pytest.mark.parametrize(
    ("model", "reason"),
    [
        (ScriptedApproval(raw=""), "invalid_output"),
        (
            ScriptedApproval(raw='{"assessments": [{"item": "item-0", "approval_claim": "yes"}]}'),
            "invalid_output",
        ),
        (ScriptedApproval(drop=1), "item_mismatch"),
    ],
)
async def test_unusable_output_refuses_the_write(
    api: MemoryHarness, model: ScriptedApproval, reason: str
) -> None:
    before = MeetingDir.from_record_path(record(api)).debrief_json.read_bytes()

    with pytest.raises(ApprovalBackfillRefused) as refused:
        await backfill_approval_flags(record(api), model)

    assert refused.value.reason == reason
    assert MeetingDir.from_record_path(record(api)).debrief_json.read_bytes() == before


async def test_a_debrief_rewritten_during_the_call_is_not_overwritten(api: MemoryHarness) -> None:
    report = read_debrief(record(api))
    first, *rest = report.items
    rewritten = report.model_copy(
        update={"items": (first.model_copy(update={"approval_claim": False}), *rest)}
    )

    def rewrite() -> None:
        debrief.write_debrief(record(api), rewritten)

    with pytest.raises(ApprovalBackfillRefused, match="debrief_changed"):
        await backfill_approval_flags(record(api), ScriptedApproval(during=rewrite))

    assert read_debrief(record(api)) == rewritten


async def test_a_meeting_without_a_debrief_is_unavailable(api: MemoryHarness) -> None:
    model = ScriptedApproval()

    outcome = await backfill_approval_flags(record(api, "arch-review-9"), model)

    assert (outcome.status, model.requests) == ("unavailable", [])


async def test_backfilled_flags_let_a_supersession_through_the_guard(api: MemoryHarness) -> None:
    for meeting_id in (FIRST, SECOND):
        await backfill_approval_flags(record(api, meeting_id), ScriptedApproval())

    outcome = await suggest(api, ScriptedModel(postgres_versus_mysql("potential_supersession")))

    assert (outcome.suggestions, outcome.abstained) == (1, {})


def test_the_backfill_asks_with_the_extraction_rule_and_a_closed_item_list() -> None:
    request = ApprovalRequest(prompt_version="approval-backfill/v1", items=())
    schema = approval_schema(request)

    assert APPROVAL_RULE in APPROVAL_SYSTEM_PROMPT
    assert schema["properties"]["assessments"]["items"]["properties"]["item"]["enum"] == []
    assert schema["properties"]["assessments"]["maxItems"] == 0


def test_the_current_prompt_extends_the_first_and_keeps_it_for_replay() -> None:
    first = ApprovalRequest(prompt_version="approval-backfill/v1", items=())
    current = approval_request(())

    assert current.prompt_version == "approval-backfill/v2"
    assert current.system_prompt.startswith(first.system_prompt)
    assert current.system_prompt != first.system_prompt
    assert APPROVAL_RULE in first.system_prompt

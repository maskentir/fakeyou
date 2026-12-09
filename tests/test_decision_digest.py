from collections.abc import AsyncIterator
from typing import Any

import pytest

from fakeyou.config.settings import Settings
from fakeyou.debrief.lineage_suggestions import read_suggestions
from tests.test_api_memory import MemoryHarness
from tests.test_decisions import FIRST, MEETINGS, OWNER_APPROVAL_CLAIM, SECOND
from tests.test_lineage import (
    EARLY,
    LATE,
    MANAGED,
    MYSQL,
    POSTGRES,
    curated,
    imported,
    record_ids,
    seed,
)
from tests.test_lineage_suggest import (
    SCOPES,
    ScriptedModel,
    paths,
    postgres_versus_mysql,
    suggest,
)

WEEK_OF_SECOND = "since=2026-10-07T00:00:00%2B00:00&until=2026-10-14T00:00:00%2B00:00"


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[MemoryHarness]:
    harness = MemoryHarness(settings)
    try:
        seed(harness, FIRST, EARLY)
        seed(harness, SECOND, LATE)
        yield harness
    finally:
        await harness.aclose()


async def digest(api: MemoryHarness, query: str = WEEK_OF_SECOND) -> dict[str, Any]:
    response = await api.get(f"/v1/decisions/digest?{query}")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


def pairs(relations: list[dict[str, Any]]) -> list[tuple[str, str, str, str]]:
    return [
        (
            relation["relationship"],
            relation["source"],
            relation["earlier"]["text"],
            relation["later"]["text"],
        )
        for relation in relations
    ]


async def test_the_digest_covers_only_meetings_inside_the_window(api: MemoryHarness) -> None:
    body = await digest(api)

    assert [meeting["meeting_id"] for meeting in body["meetings"]] == [SECOND]
    assert {record["meeting_id"] for record in body["records"]} == {SECOND}
    assert [record["text"] for record in body["needs_owner"]] == [MANAGED]
    assert body["owner_approved"] is False


async def test_an_owner_curated_supersession_is_a_change(api: MemoryHarness) -> None:
    ids = await record_ids(api)
    await imported(
        api,
        curated(SECOND, (ids[FIRST, POSTGRES], ids[SECOND, MYSQL], "potential_supersession")),
    )

    body = await digest(api)

    assert pairs(body["changes"]) == [("potential_supersession", "owner_curated", POSTGRES, MYSQL)]
    assert (body["conflicts"], body["pending_review"]) == ([], [])


async def test_a_pending_contradiction_waits_for_review_and_shows_as_a_conflict(
    api: MemoryHarness,
) -> None:
    await suggest(api, ScriptedModel(postgres_versus_mysql("potential_contradiction")))

    body = await digest(api)

    expected = [("potential_contradiction", "machine_suggested", POSTGRES, MYSQL)]
    assert pairs(body["pending_review"]) == expected
    assert pairs(body["conflicts"]) == expected
    assert body["changes"] == []


def flagged(meeting_id: str) -> list[dict[str, Any]]:
    return [
        {**item, "approval_claim": item["text"] == OWNER_APPROVAL_CLAIM}
        for item in MEETINGS[meeting_id]["items"]
    ]


@pytest.mark.parametrize(
    ("review", "changes"),
    [
        ("accepted", [("potential_supersession", "owner_accepted", POSTGRES, MYSQL)]),
        ("rejected", []),
    ],
)
async def test_a_reviewed_supersession_counts_only_when_accepted(
    api: MemoryHarness, review: str, changes: list[tuple[str, str, str, str]]
) -> None:
    seed(api, FIRST, EARLY, items=flagged(FIRST))
    seed(api, SECOND, LATE, items=flagged(SECOND))
    run = await suggest(api, ScriptedModel(postgres_versus_mysql("potential_supersession")))
    document = read_suggestions(SCOPES[1], paths(api)(SECOND)).document
    assert document is not None
    [suggestion] = document.suggestions
    reviewed = await api.post(
        f"/v1/decisions/lineage/{SECOND}/suggestions/{suggestion.suggestion_id}",
        json={"review": review, "replaces": run.revision},
    )
    assert reviewed.status_code == 200, reviewed.text

    body = await digest(api)

    assert pairs(body["changes"]) == changes
    assert body["pending_review"] == []


async def test_a_related_pending_suggestion_waits_for_review_without_conflict(
    api: MemoryHarness,
) -> None:
    await suggest(api, ScriptedModel(postgres_versus_mysql("related_discussion")))

    body = await digest(api)

    assert pairs(body["pending_review"]) == [
        ("related_discussion", "machine_suggested", POSTGRES, MYSQL)
    ]
    assert (body["conflicts"], body["changes"]) == ([], [])


async def test_a_pair_both_curated_and_suggested_appears_once_as_curated(
    api: MemoryHarness,
) -> None:
    ids = await record_ids(api)
    await imported(
        api,
        curated(SECOND, (ids[FIRST, POSTGRES], ids[SECOND, MYSQL], "potential_supersession")),
    )
    await suggest(api, ScriptedModel(postgres_versus_mysql("potential_contradiction")))

    body = await digest(api)

    assert pairs(body["changes"]) == [("potential_supersession", "owner_curated", POSTGRES, MYSQL)]
    assert (body["conflicts"], body["pending_review"]) == ([], [])


async def test_an_empty_window_is_refused(api: MemoryHarness) -> None:
    response = await api.get(
        "/v1/decisions/digest?since=2026-10-14T00:00:00%2B00:00&until=2026-10-07T00:00:00%2B00:00"
    )

    assert response.status_code == 400

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote

import pytest

from fakeyou.api.schemas import SessionCreate, build_snapshot
from fakeyou.config.settings import Settings
from fakeyou.debrief.lineage_suggest import LineagePorts, SuggestOutcome, suggest_lineage
from fakeyou.debrief.lineage_suggestions import read_suggestions
from fakeyou.debrief.register import MeetingScope
from fakeyou.persistence.layout import MeetingDir
from tests.test_api_memory import MemoryHarness
from tests.test_api_sessions import AT, SESSION_PAYLOAD, STATUS_AT
from tests.test_decisions import FIRST, MEETINGS, OWNER_APPROVAL_CLAIM, SECOND
from tests.test_lineage import (
    MANAGED,
    MYSQL,
    POSTGRES,
    curated,
    imported,
    record_ids,
    seed,
)
from tests.test_lineage_suggest import (
    GENERATED,
    IDENTITY,
    HashEmbedder,
    ScriptedModel,
    paths,
    postgres_versus_mysql,
)

NOW = datetime(2026, 10, 3, tzinfo=UTC)
FIRST_AT = "2026-09-20T12:00:00+00:00"
SECOND_AT = "2026-09-27T12:00:00+00:00"
SINCE = "since=2026-09-01T00:00:00%2B00:00"


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[MemoryHarness]:
    harness = MemoryHarness(settings)
    try:
        seed(harness, FIRST, FIRST_AT)
        seed(harness, SECOND, SECOND_AT)
        yield harness
    finally:
        await harness.aclose()


def scopes() -> tuple[MeetingScope, MeetingScope]:
    return (
        MeetingScope("demo_owner", "demo_twin", FIRST, FIRST_AT),
        MeetingScope("demo_owner", "demo_twin", SECOND, SECOND_AT),
    )


async def suggest_here(api: MemoryHarness, label: str) -> SuggestOutcome:
    ports = LineagePorts(ScriptedModel(postgres_versus_mysql(label)), HashEmbedder(), IDENTITY, 50)
    return await suggest_lineage(scopes(), paths(api), SECOND, ports, generated_at=GENERATED)


async def intelligence(api: MemoryHarness, query: str = SINCE) -> dict[str, Any]:
    response = await api.get(f"/v1/decisions/intelligence?{query}")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def refused(api: MemoryHarness, query: str) -> dict[str, Any]:
    response = await api.get(f"/v1/decisions/intelligence?{query}")
    assert response.status_code in (400, 422), response.text
    body: dict[str, Any] = response.json()
    return body


def stated_claim(text: str) -> dict[str, Any]:
    return {
        "kind": "decision_claim",
        "status": "stated",
        "text": text,
        "evidence": [
            {"entry_id": "transcript:e1", "quote": "move the billing service to Postgres 17"}
        ],
    }


def needs_owner_claim(text: str) -> dict[str, Any]:
    return {
        "kind": "owner_decision",
        "status": "needs_owner",
        "text": text,
        "evidence": [{"entry_id": "transcript:e4", "quote": "Who owns the rollback plan?"}],
    }


async def test_needs_owner_lists_all_time_oldest_first(api: MemoryHarness) -> None:
    body = await intelligence(api)

    section = body["needs_owner"]
    assert section["total"] == 1
    [item] = section["items"]
    assert item["text"] == MANAGED
    assert item["age_days"] == 6
    assert body["owner_approved"] is False


async def test_current_claims_partition_by_status(api: MemoryHarness) -> None:
    body = await intelligence(api)

    texts = [item["text"] for item in body["current_claims"]["items"]]
    assert POSTGRES in texts
    assert body["current_claims"]["total"] == 6
    assert body["unclear"]["total"] == 0


async def test_an_uncertain_withdrawal_renders_as_unclear(api: MemoryHarness) -> None:
    seed(
        api,
        "m-unclear",
        "2026-09-13T12:00:00+00:00",
        fixture=FIRST,
        items=[
            {
                "kind": "proposal",
                "status": "uncertain",
                "text": "The freeze was withdrawn after the incident.",
                "evidence": [
                    {
                        "entry_id": "transcript:e2",
                        "quote": "freeze schema changes until the migration is done",
                    }
                ],
            }
        ],
    )

    body = await intelligence(api)

    assert [item["text"] for item in body["unclear"]["items"]] == [
        "The freeze was withdrawn after the incident."
    ]
    assert body["unclear"]["subtotals"][2] == {"bucket": "8_30", "total": 1}


async def test_a_settled_supersession_annotates_without_erasing(
    api: MemoryHarness,
) -> None:
    ids = await record_ids(api)
    await imported(
        api,
        curated(SECOND, (ids[FIRST, POSTGRES], ids[SECOND, MYSQL], "potential_supersession")),
    )

    body = await intelligence(api)

    earlier = [item for item in body["current_claims"]["items"] if item["text"] == POSTGRES]
    assert [item["may_be_replaced_by_record_ids"] for item in earlier] == [[ids[SECOND, MYSQL]]]
    later = [item for item in body["current_claims"]["items"] if item["text"] == MYSQL]
    assert [item["may_replace_record_ids"] for item in later] == [[ids[FIRST, POSTGRES]]]
    assert [item["relationship"] for item in body["changes"]["items"]] == ["potential_supersession"]
    assert body["changes"]["total_links"] == 1


async def test_a_pending_contradiction_conflicts_and_queues_regardless_of_window(
    api: MemoryHarness,
) -> None:
    await suggest_here(api, "potential_contradiction")

    body = await intelligence(api, "since=2026-09-29T00:00:00%2B00:00")

    assert [item["relationship"] for item in body["pending_review"]["items"]] == [
        "potential_contradiction"
    ]
    assert body["changes"]["total_links"] == 0
    assert body["conflicts"]["total_links"] == 0


async def test_a_rejected_suggestion_leaves_every_section(api: MemoryHarness) -> None:
    run = await suggest_here(api, "potential_contradiction")
    document = read_suggestions(scopes()[1], paths(api)(SECOND)).document
    assert document is not None
    [suggestion] = document.suggestions
    reviewed = await api.post(
        f"/v1/decisions/lineage/{SECOND}/suggestions/{suggestion.suggestion_id}",
        json={"review": "rejected", "replaces": run.revision},
    )
    assert reviewed.status_code == 200, reviewed.text

    body = await intelligence(api)

    assert body["pending_review"]["total_links"] == 0
    assert body["conflicts"]["total_links"] == 0
    assert body["relations"]["rejected"] == 1


def flagged(meeting_id: str) -> list[dict[str, Any]]:
    return [
        {**item, "approval_claim": item["text"] == OWNER_APPROVAL_CLAIM}
        for item in MEETINGS[meeting_id]["items"]
    ]


async def test_an_accepted_supersession_settles_a_change(api: MemoryHarness) -> None:
    seed(api, FIRST, FIRST_AT, items=flagged(FIRST))
    seed(api, SECOND, SECOND_AT, items=flagged(SECOND))
    run = await suggest_here(api, "potential_supersession")
    document = read_suggestions(scopes()[1], paths(api)(SECOND)).document
    assert document is not None
    [suggestion] = document.suggestions
    reviewed = await api.post(
        f"/v1/decisions/lineage/{SECOND}/suggestions/{suggestion.suggestion_id}",
        json={"review": "accepted", "replaces": run.revision},
    )
    assert reviewed.status_code == 200, reviewed.text

    body = await intelligence(api)

    assert [item["relationship"] for item in body["changes"]["items"]] == ["potential_supersession"]
    assert body["changes"]["items"][0]["review"] == "accepted"


async def test_a_needs_owner_record_survives_supersession(api: MemoryHarness) -> None:
    ids = await record_ids(api)
    await imported(
        api, curated(SECOND, (ids[FIRST, POSTGRES], ids[SECOND, MANAGED], "potential_supersession"))
    )

    body = await intelligence(api)

    [item] = [item for item in body["needs_owner"]["items"] if item["text"] == MANAGED]
    assert item["may_replace_record_ids"] == [ids[FIRST, POSTGRES]]
    [earlier] = [item for item in body["current_claims"]["items"] if item["text"] == POSTGRES]
    assert earlier["may_be_replaced_by_record_ids"] == [ids[SECOND, MANAGED]]


async def test_twin_narrowing_limits_every_section(api: MemoryHarness) -> None:
    seed(api, "m-twin", "2026-09-25T12:00:00+00:00", twin_id="other_twin", fixture=FIRST)

    scoped = await intelligence(api, f"{SINCE}&twin_id=other_twin")
    assert scoped["current_claims"]["total"] == 4
    assert scoped["needs_owner"]["total"] == 0

    empty = await intelligence(api, f"{SINCE}&twin_id=no_such_twin")
    assert empty["current_claims"]["total"] == 0
    assert empty["records"]["complete"] is False
    assert empty["relations"]["status"] == "partial"


async def test_an_empty_or_unparsable_window_is_refused(api: MemoryHarness) -> None:
    refused_window = await refused(api, "since=2026-10-04T00:00:00%2B00:00")
    assert refused_window["error"]["code"] == "input.invalid"

    naive = await refused(api, "since=2026-09-01T00:00:00")
    assert naive["error"]["code"] in ("input.invalid", "validation.error")

    malformed = await refused(api, "twin_id=NOPE!!")
    assert malformed["error"]["code"] in ("input.invalid", "validation.error")


async def test_a_read_leaves_every_file_byte_identical(api: MemoryHarness) -> None:
    before = {
        str(path): path.read_bytes()
        for path in sorted(api.settings.paths.record_dir.rglob("*"))
        if path.is_file()
    }

    await intelligence(api)

    after = {
        str(path): path.read_bytes()
        for path in sorted(api.settings.paths.record_dir.rglob("*"))
        if path.is_file()
    }
    assert before == after


async def test_cursor_pages_walk_every_item_once(api: MemoryHarness) -> None:
    seed(
        api,
        "m-extra",
        "2026-08-24T12:00:00+00:00",
        fixture=FIRST,
        items=[needs_owner_claim("Decide the on-call rotation.")],
    )

    first = await intelligence(api, f"{SINCE}&limit=1")
    assert first["needs_owner"]["total"] == 2
    assert len(first["needs_owner"]["items"]) == 1
    cursor = first["needs_owner"]["next_cursor"]
    assert cursor is not None

    second = await intelligence(api, f"{SINCE}&limit=1&needs_owner_cursor={quote(cursor)}")
    assert len(second["needs_owner"]["items"]) == 1
    assert second["needs_owner"]["next_cursor"] is None
    seen = first["needs_owner"]["items"] + second["needs_owner"]["items"]
    assert {item["text"] for item in seen} == {MANAGED, "Decide the on-call rotation."}

    mismatched = await refused(api, f"{SINCE}&limit=2&needs_owner_cursor={quote(cursor)}")
    assert mismatched["error"]["code"] == "input.invalid"

    seed(
        api,
        "m-newer",
        "2026-10-02T12:00:00+00:00",
        fixture=FIRST,
        items=[needs_owner_claim("Decide the deploy freeze.")],
    )
    stale = await refused(api, f"{SINCE}&limit=1&needs_owner_cursor={quote(cursor)}")
    assert stale["error"]["code"] == "input.invalid"


async def test_age_buckets_follow_meeting_age(api: MemoryHarness) -> None:
    seed(
        api,
        "m-week",
        "2026-09-28T12:00:00+00:00",
        fixture=FIRST,
        items=[stated_claim("Week claim.")],
    )
    seed(
        api,
        "m-month",
        "2026-09-13T12:00:00+00:00",
        fixture=FIRST,
        items=[stated_claim("Month claim.")],
    )
    seed(
        api,
        "m-quarter",
        "2026-08-04T12:00:00+00:00",
        fixture=FIRST,
        items=[stated_claim("Quarter claim.")],
    )
    seed(
        api,
        "m-year",
        "2025-09-28T12:00:00+00:00",
        fixture=FIRST,
        items=[stated_claim("Year claim.")],
    )

    body = await intelligence(api, "since=2020-01-01T00:00:00%2B00:00")

    buckets = {
        item["text"]: (item["age_bucket"], item["age_days"])
        for item in body["current_claims"]["items"]
    }
    assert buckets["Week claim."] == ("0_7", 5)
    assert buckets["Month claim."] == ("8_30", 20)
    assert buckets["Quarter claim."] == ("31_90", 60)
    assert buckets["Year claim."] == ("over_90", 370)


async def test_a_naive_meeting_time_ages_unknown(api: MemoryHarness) -> None:
    seed(
        api,
        "m-naive",
        "2026-09-05T12:00:00",
        fixture=FIRST,
        items=[stated_claim("Naive claim.")],
    )

    body = await intelligence(api)

    matches = [item for item in body["current_claims"]["items"] if item["text"] == "Naive claim."]
    assert [(item["age_days"], item["age_bucket"]) for item in matches] == [(None, "unknown")]
    assert body["records"]["unknown_meeting_time"] >= 1
    assert body["records"]["complete"] is False


async def test_a_future_meeting_time_counts_without_age(api: MemoryHarness) -> None:
    seed(
        api,
        "m-future",
        "2026-10-05T12:00:00+00:00",
        fixture=FIRST,
        items=[stated_claim("Future claim.")],
    )

    body = await intelligence(api)

    matches = [item for item in body["current_claims"]["items"] if item["text"] == "Future claim."]
    assert [(item["age_days"], item["age_bucket"]) for item in matches] == [(0, "0_7")]
    assert body["records"]["future_meeting_time"] >= 1
    assert body["records"]["complete"] is False


async def test_missing_and_invalid_sidecars_show_in_coverage(api: MemoryHarness) -> None:
    create = SessionCreate.model_validate(
        {
            "link": "https://meet.google.com/abc-defg-hij",
            "meeting_id": "m-missing",
            "owner_id": "demo_owner",
            "twin_id": "demo_twin",
            "audio": True,
            "conversation": True,
            "persona": {
                **SESSION_PAYLOAD["persona"],
                "owner_id": "demo_owner",
                "twin_id": "demo_twin",
            },
        }
    )
    snapshot = build_snapshot(create, meeting_id="m-missing", at=AT)
    api.status.seed(snapshot.model_dump(mode="json"), STATUS_AT)

    suggestions_path = MeetingDir.from_record_path(paths(api)(SECOND)).lineage_suggestions
    suggestions_path.write_text("not json", encoding="utf-8")

    body = await intelligence(api)

    assert body["records"]["missing"] >= 1
    assert body["records"]["complete"] is False
    assert body["relations"]["suggestions_invalid"] == 1
    assert body["relations"]["status"] == "partial"


async def test_another_owners_records_never_appear(api: MemoryHarness) -> None:
    seed(
        api,
        "m-other",
        "2026-09-26T12:00:00+00:00",
        owner_id="other_owner",
        twin_id="other_twin",
        fixture=FIRST,
    )

    body = await intelligence(api)

    meetings = {record["meeting_id"] for record in body["current_claims"]["items"]}
    assert "m-other" not in meetings

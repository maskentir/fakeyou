import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from fakeyou.config.settings import Settings
from fakeyou.debrief.debrief import read_debrief
from fakeyou.debrief.lineage import lineage_revision
from fakeyou.debrief.lineage_suggestions import (
    ClassifierIdentity,
    LineageSuggestions,
    Suggestion,
    SuggestionReview,
    publish_suggestions,
    read_suggestions,
    suggestion_for,
    suggestions_path,
)
from fakeyou.debrief.register import DecisionRecord, MeetingScope, records_from_report
from fakeyou.persistence.ingestion_status import record_lock
from tests.test_api_memory import MemoryHarness
from tests.test_decisions import FIRST, MEETINGS, SECOND, write_debrief
from tests.test_lineage import (
    EARLY,
    LATE,
    MYSQL,
    OWNER,
    POSTGRES,
    TWIN,
    accounting,
    curated,
    imported,
    lineage,
    seed,
)
from tests.test_lineage_suggest import (
    IDENTITY,
    SCOPES,
    ScriptedModel,
    paths,
    postgres_versus_mysql,
    suggest,
)

GENERATED = datetime(2026, 10, 11, tzinfo=UTC)
CLASSIFIER = ClassifierIdentity(
    provider="google",
    model="gemini-3.8-flash",
    prompt_version="lineage-classifier/v3",
    validator_version="v3",
    retrieval="embedding",
)


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[MemoryHarness]:
    harness = MemoryHarness(settings)
    try:
        yield harness
    finally:
        await harness.aclose()


def records(path: Path, meeting_id: str, at: str) -> dict[str, DecisionRecord]:
    scope = MeetingScope(OWNER, TWIN, meeting_id, at)
    return {record.text: record for record in records_from_report(scope, read_debrief(path))}


def seeded(api: MemoryHarness) -> tuple[Path, DecisionRecord, DecisionRecord]:
    first = records(seed(api, FIRST, EARLY), FIRST, EARLY)
    later_path = seed(api, SECOND, LATE)
    return later_path, first[POSTGRES], records(later_path, SECOND, LATE)[MYSQL]


def document(*suggestions: Suggestion, **changes: Any) -> LineageSuggestions:
    return LineageSuggestions(
        schema_version="decision_lineage_suggestions/v1",
        owner_id=OWNER,
        twin_id=TWIN,
        meeting_id=SECOND,
        generated_at=GENERATED,
        classifier=CLASSIFIER,
        suggestions=suggestions,
        abstained={"approval_unassessed": 2},
        **changes,
    )


def contradiction(earlier: DecisionRecord, later: DecisionRecord) -> Suggestion:
    return suggestion_for(
        later.scope,
        earlier,
        later,
        "potential_contradiction",
        ((earlier.evidence[0].entry_id,), (later.evidence[0].entry_id,)),
    )


def suggestion_accounting(**counts: int) -> dict[str, int]:
    return dict.fromkeys(("pending", "accepted", "rejected", "invalidated", "unresolved"), 0) | (
        counts
    )


async def test_a_suggestion_is_served_apart_from_curated_lineage_and_unreviewed(
    api: MemoryHarness,
) -> None:
    later_path, postgres, mysql = seeded(api)
    revision = publish_suggestions(later_path, document(contradiction(postgres, mysql)))

    incoming = await lineage(api, mysql.record_id)
    outgoing = await lineage(api, postgres.record_id)

    assert revision == lineage_revision(suggestions_path(later_path).read_bytes())
    assert incoming["comparisons"] == []
    assert incoming["accounting"] == accounting(not_compared=4)
    assert incoming["suggestion_accounting"] == suggestion_accounting(pending=1)
    [suggested] = incoming["suggestions"]
    [mirrored] = outgoing["suggestions"]
    assert suggested["suggestion_id"] == mirrored["suggestion_id"]
    assert (suggested["direction"], mirrored["direction"]) == ("incoming", "outgoing")
    assert suggested["other"]["record_id"] == postgres.record_id
    assert suggested["method"] == "machine_suggested"
    assert suggested["review_status"] == "pending"
    assert suggested["reviewed_at"] is None
    assert suggested["owner_approved"] is False
    assert suggested["authority"] == "derived_candidate"
    assert suggested["classifier"] == CLASSIFIER.model_dump()
    assert suggested["revision"] == revision
    assert suggested["earlier_evidence"] == [postgres.evidence[0].entry_id]
    later_meeting = next(item for item in incoming["meetings"] if item["meeting_id"] == SECOND)
    assert (later_meeting["suggestions"], later_meeting["suggestions_revision"]) == (
        "available",
        revision,
    )
    assert (later_meeting["lineage"], later_meeting["lineage_revision"]) == ("missing", None)


async def test_curated_lineage_is_unchanged_next_to_suggestions(api: MemoryHarness) -> None:
    later_path, postgres, mysql = seeded(api)
    await imported(
        api, curated(SECOND, (postgres.record_id, mysql.record_id, "potential_contradiction"))
    )
    before = await lineage(api, mysql.record_id)

    publish_suggestions(later_path, document(contradiction(postgres, mysql)))
    after = await lineage(api, mysql.record_id)

    assert after["comparisons"] == before["comparisons"]
    assert after["accounting"] == before["accounting"]
    assert len(after["suggestions"]) == 1


async def test_a_changed_source_invalidates_a_suggestion(
    api: MemoryHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    later_path, postgres, mysql = seeded(api)
    publish_suggestions(later_path, document(contradiction(postgres, mysql)))
    relabelled = json.loads(json.dumps(MEETINGS[FIRST]))
    relabelled["transcript"][0]["participant_id"] = "budi"
    monkeypatch.setitem(MEETINGS, "arch-review-1-relabelled", relabelled)

    write_debrief(api, FIRST, fixture="arch-review-1-relabelled")
    body = await lineage(api, mysql.record_id)

    assert body["suggestions"] == []
    assert body["suggestion_accounting"] == suggestion_accounting(invalidated=1)


async def test_a_tampered_suggestion_file_serves_nothing_and_says_so(
    api: MemoryHarness,
) -> None:
    later_path, postgres, mysql = seeded(api)
    publish_suggestions(later_path, document(contradiction(postgres, mysql)))
    path = suggestions_path(later_path)
    path.write_text(
        path.read_text("utf-8").replace("potential_contradiction", "potential_supersession"),
        encoding="utf-8",
    )

    body = await lineage(api, mysql.record_id)

    later_meeting = next(item for item in body["meetings"] if item["meeting_id"] == SECOND)
    assert body["suggestions"] == []
    assert later_meeting["suggestions"] == "invalid"


async def test_another_scope_in_the_file_is_invalid(api: MemoryHarness) -> None:
    later_path, postgres, mysql = seeded(api)
    publish_suggestions(
        later_path, document(contradiction(postgres, mysql)).model_copy(update={"twin_id": "x"})
    )

    body = await lineage(api, mysql.record_id)

    assert body["suggestions"] == []
    assert body["meetings"][1]["suggestions"] == "invalid"


def test_a_review_time_belongs_only_to_a_decided_review() -> None:
    SuggestionReview(state="accepted", reviewed_at=GENERATED)
    with pytest.raises(ValidationError):
        SuggestionReview(state="pending", reviewed_at=GENERATED)
    with pytest.raises(ValidationError):
        SuggestionReview(state="rejected")


def test_a_pair_is_suggested_once_and_spans_two_meetings(api: MemoryHarness) -> None:
    _, postgres, mysql = seeded(api)
    suggestion = contradiction(postgres, mysql)

    with pytest.raises(ValidationError, match="more than once"):
        document(suggestion, suggestion)
    with pytest.raises(ValidationError, match="two meetings"):
        document(suggestion.model_copy(update={"earlier_meeting_id": SECOND}))


async def review(
    api: MemoryHarness, suggestion_id: str, decision: str, replaces: str, status: int = 200
) -> dict[str, Any]:
    response = await api.post(
        f"/v1/decisions/lineage/{SECOND}/suggestions/{suggestion_id}",
        json={"review": decision, "replaces": replaces},
    )
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_the_owner_accepts_a_suggestion_without_approving_anything(
    api: MemoryHarness,
) -> None:
    later_path, postgres, mysql = seeded(api)
    suggestion = contradiction(postgres, mysql)
    revision = publish_suggestions(later_path, document(suggestion))

    receipt = await review(api, suggestion.suggestion_id, "accepted", revision)
    body = await lineage(api, mysql.record_id)

    assert receipt == {
        "meeting_id": SECOND,
        "suggestion_id": suggestion.suggestion_id,
        "review_status": "accepted",
        "reviewed_at": "2026-10-03T12:00:00Z",
        "revision": lineage_revision(suggestions_path(later_path).read_bytes()),
        "outcome": "reviewed",
        "owner_approved": False,
    }
    assert receipt["revision"] != revision
    [served] = body["suggestions"]
    assert (served["review_status"], served["owner_approved"]) == ("accepted", False)
    assert body["suggestion_accounting"] == suggestion_accounting(accepted=1)
    assert body["comparisons"] == []
    assert mysql.record_id in {
        record["record_id"]
        for record in (await api.get("/v1/decisions?limit=200")).json()["records"]
    }


async def test_repeating_a_review_writes_nothing_and_changing_it_keeps_the_latest(
    api: MemoryHarness,
) -> None:
    later_path, postgres, mysql = seeded(api)
    suggestion = contradiction(postgres, mysql)
    accepted = await review(
        api,
        suggestion.suggestion_id,
        "accepted",
        publish_suggestions(later_path, document(suggestion)),
    )

    again = await review(api, suggestion.suggestion_id, "accepted", accepted["revision"])
    rejected = await review(api, suggestion.suggestion_id, "rejected", accepted["revision"])

    assert (again["outcome"], again["revision"]) == ("unchanged", accepted["revision"])
    assert rejected["review_status"] == "rejected"
    body = await lineage(api, mysql.record_id)
    assert body["suggestion_accounting"] == suggestion_accounting(rejected=1)


async def test_a_review_from_a_stale_read_is_refused(api: MemoryHarness) -> None:
    later_path, postgres, mysql = seeded(api)
    suggestion = contradiction(postgres, mysql)
    revision = publish_suggestions(later_path, document(suggestion))
    await review(api, suggestion.suggestion_id, "accepted", revision)

    body = await review(api, suggestion.suggestion_id, "rejected", revision, status=409)

    assert body["error"]["code"] == "decision_lineage.revision_stale"
    assert (await lineage(api, mysql.record_id))["suggestions"][0]["review_status"] == "accepted"


async def test_unknown_suggestions_meetings_and_files_answer_not_found(
    api: MemoryHarness,
) -> None:
    later_path, postgres, mysql = seeded(api)
    suggestion = contradiction(postgres, mysql)
    missing = await review(api, suggestion.suggestion_id, "accepted", "0" * 32, status=404)
    revision = publish_suggestions(later_path, document(suggestion))

    unknown = await review(api, "f" * 32, "accepted", revision, status=404)
    foreign = await api.post(
        f"/v1/decisions/lineage/rival-review/suggestions/{suggestion.suggestion_id}",
        json={"review": "accepted", "replaces": revision},
    )

    assert foreign.status_code == 404
    assert missing == unknown == foreign.json()


async def test_an_invalidated_suggestion_cannot_be_reviewed(
    api: MemoryHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    later_path, postgres, mysql = seeded(api)
    suggestion = contradiction(postgres, mysql)
    revision = publish_suggestions(later_path, document(suggestion))
    relabelled = json.loads(json.dumps(MEETINGS[FIRST]))
    relabelled["transcript"][0]["participant_id"] = "budi"
    monkeypatch.setitem(MEETINGS, "arch-review-1-relabelled", relabelled)
    write_debrief(api, FIRST, fixture="arch-review-1-relabelled")

    body = await review(api, suggestion.suggestion_id, "accepted", revision, status=400)

    assert "lineage_suggestion_not_current" in body["error"]["message"]


async def test_a_locked_meeting_refuses_the_review_and_keeps_the_file(
    api: MemoryHarness,
) -> None:
    later_path, postgres, mysql = seeded(api)
    suggestion = contradiction(postgres, mysql)
    revision = publish_suggestions(later_path, document(suggestion))
    stored = suggestions_path(later_path).read_bytes()

    with record_lock(later_path, purpose="forget"):
        body = await review(api, suggestion.suggestion_id, "accepted", revision, status=409)

    assert body["error"]["code"] == "decision_lineage.locked"
    assert suggestions_path(later_path).read_bytes() == stored


async def review_statistics_view(api: MemoryHarness) -> dict[str, Any]:
    response = await api.get("/v1/decisions/lineage/review-statistics")
    assert response.status_code == 200, response.text
    body: dict[str, Any] = response.json()
    return body


async def test_review_statistics_count_reviews_per_classifier_and_label(
    api: MemoryHarness,
) -> None:
    seed(api, FIRST, EARLY)
    seed(api, SECOND, LATE)
    first = await suggest(api, ScriptedModel(postgres_versus_mysql("potential_contradiction")))

    pending = await review_statistics_view(api)
    document = read_suggestions(SCOPES[1], paths(api)(SECOND)).document
    assert document is not None
    [suggestion] = document.suggestions
    reviewed = await api.post(
        f"/v1/decisions/lineage/{SECOND}/suggestions/{suggestion.suggestion_id}",
        json={"review": "rejected", "replaces": first.revision},
    )
    assert reviewed.status_code == 200, reviewed.text
    after = await review_statistics_view(api)

    assert (pending["meetings_with_suggestions"], pending["unreadable_suggestion_files"]) == (1, 0)
    [before_tally] = pending["tallies"]
    assert (before_tally["pending"], before_tally["acceptance_rate"]) == (1, None)
    [tally] = after["tallies"]
    assert {key: tally[key] for key in ("relationship", "prompt_version", "model")} == {
        "relationship": "potential_contradiction",
        "prompt_version": IDENTITY.prompt_version,
        "model": IDENTITY.model,
    }
    assert (tally["accepted"], tally["rejected"], tally["pending"], tally["acceptance_rate"]) == (
        0,
        1,
        0,
        0.0,
    )


async def test_a_pending_suggestion_whose_source_changed_counts_as_stale(
    api: MemoryHarness,
) -> None:
    seed(api, FIRST, EARLY)
    seed(api, SECOND, LATE)
    await suggest(api, ScriptedModel(postgres_versus_mysql("related_discussion")))
    seed(
        api,
        SECOND,
        LATE,
        items=[item for item in MEETINGS[SECOND]["items"] if item["text"] != MYSQL],
    )

    [tally] = (await review_statistics_view(api))["tallies"]

    assert (tally["pending"], tally["stale"]) == (0, 1)

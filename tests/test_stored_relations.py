from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from fakeyou.debrief.lineage import (
    BoundComparison,
    DecisionLineage,
    Relationship,
    publish_lineage,
)
from fakeyou.debrief.lineage_suggestions import (
    ClassifierIdentity,
    LineageSuggestions,
    ReviewState,
    SuggestedRelationship,
    Suggestion,
    SuggestionReview,
    publish_suggestions,
    suggestion_for,
)
from fakeyou.debrief.register import DecisionRecord, MeetingScope
from fakeyou.debrief.stored_relations import load_stored_relations

OWNER = "demo_owner"
TWIN = "demo_twin"
EARLY = "2026-10-03T12:00:00+00:00"
LATE = "2026-10-10T12:00:00+00:00"
AT = datetime(2026, 10, 11, tzinfo=UTC)

EARLIER_ID = "a" * 32
LATER_ID = "b" * 32
EARLIER_PRINT = "c" * 32
LATER_PRINT = "d" * 32


def scope(meeting_id: str, at: str, twin_id: str = TWIN) -> MeetingScope:
    return MeetingScope(owner_id=OWNER, twin_id=twin_id, meeting_id=meeting_id, created_at=at)


def record(
    record_id: str, meeting_id: str, at: str, fingerprint: str, twin_id: str = TWIN
) -> DecisionRecord:
    return DecisionRecord(
        record_id=record_id,
        scope=scope(meeting_id, at, twin_id=twin_id),
        index=0,
        kind="decision_claim",
        status="stated",
        text=f"record {record_id[:8]}",
        assignee_claim=None,
        due_text=None,
        evidence=(),
        generated_at=AT,
        source_fingerprint=fingerprint,
    )


def paths(root: Path) -> Callable[[str], Path]:
    def record_path_for(meeting_id: str) -> Path:
        path = root / meeting_id / "record.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        return path

    return record_path_for


def lineage_document(
    meeting_id: str,
    *pairs: tuple[str, str, str, str, Relationship],
    earlier_meeting: str = "m1",
) -> DecisionLineage:
    return DecisionLineage(
        schema_version="decision_lineage/v1",
        owner_id=OWNER,
        twin_id=TWIN,
        meeting_id=meeting_id,
        method="manual_curated",
        imported_at=AT,
        comparisons=tuple(
            BoundComparison(
                earlier_record_id=earlier,
                earlier_meeting_id=earlier_meeting,
                earlier_fingerprint=earlier_print,
                later_record_id=later,
                later_fingerprint=later_print,
                relationship=label,
            )
            for earlier, later, earlier_print, later_print, label in pairs
        ),
    )


def suggested(
    later_scope: MeetingScope,
    earlier: DecisionRecord,
    later: DecisionRecord,
    label: SuggestedRelationship,
    review: ReviewState = "pending",
) -> Suggestion:
    made = suggestion_for(later_scope, earlier, later, label, (("quote one",), ("quote two",)))
    if review == "pending":
        return made
    return made.model_copy(update={"review": SuggestionReview(state=review, reviewed_at=AT)})


def suggestion_document(meeting_scope: MeetingScope, *made: Suggestion) -> LineageSuggestions:
    return LineageSuggestions(
        schema_version="decision_lineage_suggestions/v1",
        owner_id=OWNER,
        twin_id=TWIN,
        meeting_id=meeting_scope.meeting_id,
        generated_at=AT,
        classifier=ClassifierIdentity(
            provider="synthetic",
            model="synthetic",
            prompt_version="lineage-classifier/v3",
            validator_version="v3",
            retrieval="lexical",
        ),
        suggestions=made,
        abstained={},
    )


def records_by_id(*found: DecisionRecord) -> dict[str, DecisionRecord]:
    return {item.record_id: item for item in found}


def test_a_current_curated_link_loads_before_suggestions(tmp_path: Path) -> None:
    earlier = record(EARLIER_ID, "m1", EARLY, EARLIER_PRINT)
    later = record(LATER_ID, "m2", LATE, LATER_PRINT)
    record_path_for = paths(tmp_path)
    publish_lineage(
        record_path_for("m2"),
        lineage_document(
            "m2",
            (
                EARLIER_ID,
                LATER_ID,
                EARLIER_PRINT,
                LATER_PRINT,
                "potential_supersession",
            ),
        ),
    )
    publish_suggestions(
        record_path_for("m2"),
        suggestion_document(
            scope("m2", LATE),
            suggested(scope("m2", LATE), earlier, later, "related_discussion"),
        ),
    )

    load = load_stored_relations(
        [scope("m1", EARLY), scope("m2", LATE)],
        record_path_for,
        records_by_id(earlier, later),
    )

    assert [(link.origin, link.review) for link in load.relations] == [
        ("curated", "curated"),
        ("suggested", "pending"),
    ]
    assert (load.invalidated, load.unresolved) == (0, 0)
    assert [source.availability for source in load.curated] == ["missing", "available"]
    assert [source.availability for source in load.suggested] == ["missing", "available"]


def test_a_stale_curated_fingerprint_counts_as_invalidated(tmp_path: Path) -> None:
    earlier = record(EARLIER_ID, "m1", EARLY, "f" * 32)
    later = record(LATER_ID, "m2", LATE, LATER_PRINT)
    record_path_for = paths(tmp_path)
    publish_lineage(
        record_path_for("m2"),
        lineage_document(
            "m2",
            (
                EARLIER_ID,
                LATER_ID,
                EARLIER_PRINT,
                LATER_PRINT,
                "potential_supersession",
            ),
        ),
    )

    load = load_stored_relations(
        [scope("m1", EARLY), scope("m2", LATE)],
        record_path_for,
        records_by_id(earlier, later),
    )

    assert load.relations == ()
    assert (load.invalidated, load.unresolved) == (1, 0)


def test_an_unknown_record_counts_as_unresolved(tmp_path: Path) -> None:
    later = record(LATER_ID, "m2", LATE, LATER_PRINT)
    record_path_for = paths(tmp_path)
    publish_lineage(
        record_path_for("m2"),
        lineage_document(
            "m2",
            (
                EARLIER_ID,
                LATER_ID,
                EARLIER_PRINT,
                LATER_PRINT,
                "potential_supersession",
            ),
        ),
    )

    load = load_stored_relations(
        [scope("m1", EARLY), scope("m2", LATE)],
        record_path_for,
        records_by_id(later),
    )

    assert load.relations == ()
    assert (load.invalidated, load.unresolved) == (0, 1)


def test_a_cross_twin_pair_counts_as_unresolved(tmp_path: Path) -> None:
    earlier = record(EARLIER_ID, "m1", EARLY, EARLIER_PRINT, twin_id="other_twin")
    later = record(LATER_ID, "m2", LATE, LATER_PRINT)
    record_path_for = paths(tmp_path)
    publish_lineage(
        record_path_for("m2"),
        lineage_document(
            "m2",
            (
                EARLIER_ID,
                LATER_ID,
                EARLIER_PRINT,
                LATER_PRINT,
                "potential_supersession",
            ),
        ),
    )

    load = load_stored_relations(
        [scope("m1", EARLY), scope("m2", LATE)],
        record_path_for,
        {earlier.record_id: earlier, later.record_id: later},
    )

    assert load.relations == ()
    assert (load.invalidated, load.unresolved) == (0, 1)


def test_a_time_inverted_pair_counts_as_invalidated(tmp_path: Path) -> None:
    earlier = record(EARLIER_ID, "m2", LATE, EARLIER_PRINT)
    later = record(LATER_ID, "m1", EARLY, LATER_PRINT)
    record_path_for = paths(tmp_path)
    publish_lineage(
        record_path_for("m1"),
        lineage_document(
            "m1",
            (EARLIER_ID, LATER_ID, EARLIER_PRINT, LATER_PRINT, "related_discussion"),
            earlier_meeting="m2",
        ),
    )

    load = load_stored_relations(
        [scope("m1", EARLY), scope("m2", LATE)],
        record_path_for,
        records_by_id(earlier, later),
    )

    assert load.relations == ()
    assert (load.invalidated, load.unresolved) == (1, 0)


def test_suggestion_reviews_load_with_their_state(tmp_path: Path) -> None:
    earlier = record(EARLIER_ID, "m1", EARLY, EARLIER_PRINT)
    later = record(LATER_ID, "m2", LATE, LATER_PRINT)
    made = suggested(scope("m2", LATE), earlier, later, "potential_contradiction")
    record_path_for = paths(tmp_path)
    publish_suggestions(record_path_for("m2"), suggestion_document(scope("m2", LATE), made))

    load = load_stored_relations(
        [scope("m1", EARLY), scope("m2", LATE)],
        record_path_for,
        records_by_id(earlier, later),
    )

    [link] = load.relations
    assert (link.origin, link.review, link.suggestion_id) == (
        "suggested",
        "pending",
        made.suggestion_id,
    )
    assert link.stored_at == AT


def test_a_rejected_suggestion_stays_visible_to_callers(tmp_path: Path) -> None:
    earlier = record(EARLIER_ID, "m1", EARLY, EARLIER_PRINT)
    later = record(LATER_ID, "m2", LATE, LATER_PRINT)
    record_path_for = paths(tmp_path)
    publish_suggestions(
        record_path_for("m2"),
        suggestion_document(
            scope("m2", LATE),
            suggested(
                scope("m2", LATE),
                earlier,
                later,
                "potential_supersession",
                "rejected",
            ),
        ),
    )

    load = load_stored_relations(
        [scope("m1", EARLY), scope("m2", LATE)],
        record_path_for,
        records_by_id(earlier, later),
    )

    [link] = load.relations
    assert link.review == "rejected"
    assert (load.invalidated, load.unresolved) == (0, 0)


def test_a_stale_suggestion_fingerprint_counts_as_invalidated(tmp_path: Path) -> None:
    earlier = record(EARLIER_ID, "m1", EARLY, EARLIER_PRINT)
    stale = record(EARLIER_ID, "m1", EARLY, "f" * 32)
    later = record(LATER_ID, "m2", LATE, LATER_PRINT)
    record_path_for = paths(tmp_path)
    publish_suggestions(
        record_path_for("m2"),
        suggestion_document(
            scope("m2", LATE),
            suggested(scope("m2", LATE), earlier, later, "potential_contradiction"),
        ),
    )

    load = load_stored_relations(
        [scope("m1", EARLY), scope("m2", LATE)],
        record_path_for,
        records_by_id(stale, later),
    )

    assert load.relations == ()
    assert (load.invalidated, load.unresolved) == (1, 0)


def test_missing_and_broken_sidecars_report_availability(tmp_path: Path) -> None:
    record_path_for = paths(tmp_path)
    broken = record_path_for("m2").parent / "decision-lineage-suggestions.json"
    broken.write_text("not json", encoding="utf-8")

    load = load_stored_relations([scope("m1", EARLY), scope("m2", LATE)], record_path_for, {})

    assert load.relations == ()
    assert [source.availability for source in load.curated] == ["missing", "missing"]
    assert [source.availability for source in load.suggested] == ["missing", "invalid"]

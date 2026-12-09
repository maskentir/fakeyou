from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from fakeyou.debrief.lineage import (
    LineageSource,
    Relationship,
    curated_link_state,
    read_lineage,
)
from fakeyou.debrief.lineage_suggestions import (
    SuggestionSource,
    read_suggestions,
    suggestion_state,
)
from fakeyou.debrief.register import DecisionRecord, MeetingScope

RelationOrigin = Literal["curated", "suggested"]
StoredReview = Literal["curated", "pending", "accepted", "rejected"]


@dataclass(frozen=True, slots=True)
class StoredRelation:
    relationship: Relationship
    earlier: DecisionRecord
    later: DecisionRecord
    origin: RelationOrigin
    review: StoredReview
    suggestion_id: str | None
    sidecar_revision: str | None
    stored_at: datetime


@dataclass(frozen=True, slots=True)
class StoredRelationLoad:
    relations: tuple[StoredRelation, ...]
    invalidated: int
    unresolved: int
    curated: tuple[LineageSource, ...]
    suggested: tuple[SuggestionSource, ...]


def load_stored_relations(
    scopes: Sequence[MeetingScope],
    record_path_for: Callable[[str], Path],
    records: dict[str, DecisionRecord],
) -> StoredRelationLoad:
    relations: list[StoredRelation] = []
    invalidated = 0
    unresolved = 0
    curated_sources: list[LineageSource] = []
    suggested_sources: list[SuggestionSource] = []
    for scope in scopes:
        path = record_path_for(scope.meeting_id)
        curated = read_lineage(scope, path)
        curated_sources.append(curated)
        lineage = curated.lineage
        if lineage is not None:
            for comparison in lineage.comparisons:
                state = curated_link_state(lineage, comparison, records)
                if state != "current":
                    if state == "invalidated":
                        invalidated += 1
                    else:
                        unresolved += 1
                    continue
                relations.append(
                    StoredRelation(
                        relationship=comparison.relationship,
                        earlier=records[comparison.earlier_record_id],
                        later=records[comparison.later_record_id],
                        origin="curated",
                        review="curated",
                        suggestion_id=None,
                        sidecar_revision=curated.revision,
                        stored_at=lineage.imported_at,
                    )
                )
        suggested = read_suggestions(scope, path)
        suggested_sources.append(suggested)
        document = suggested.document
        if document is None:
            continue
        for suggestion in document.suggestions:
            state = suggestion_state(document, suggestion, records)
            if state != "current":
                if state == "invalidated":
                    invalidated += 1
                else:
                    unresolved += 1
                continue
            review = suggestion.review
            relations.append(
                StoredRelation(
                    relationship=suggestion.relationship,
                    earlier=records[suggestion.earlier_record_id],
                    later=records[suggestion.later_record_id],
                    origin="suggested",
                    review=review.state,
                    suggestion_id=suggestion.suggestion_id,
                    sidecar_revision=suggested.revision,
                    stored_at=review.reviewed_at or document.generated_at,
                )
            )
    return StoredRelationLoad(
        relations=tuple(relations),
        invalidated=invalidated,
        unresolved=unresolved,
        curated=tuple(curated_sources),
        suggested=tuple(suggested_sources),
    )

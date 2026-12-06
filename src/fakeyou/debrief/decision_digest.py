from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from fakeyou.debrief.lineage import Relationship, meeting_time, read_lineage
from fakeyou.debrief.lineage_suggestions import read_suggestions, suggestion_state
from fakeyou.debrief.register import (
    DecisionRecord,
    MeetingScope,
    RegisterQuery,
    build_register,
)

ChangeSource = Literal["owner_curated", "owner_accepted", "machine_suggested"]


@dataclass(frozen=True, slots=True)
class DigestRelation:
    relationship: Relationship
    earlier: DecisionRecord
    later: DecisionRecord
    source: ChangeSource


@dataclass(frozen=True, slots=True)
class DecisionDigest:
    since: datetime
    until: datetime
    meetings: tuple[MeetingScope, ...]
    records: tuple[DecisionRecord, ...]
    changes: tuple[DigestRelation, ...]
    conflicts: tuple[DigestRelation, ...]
    needs_owner: tuple[DecisionRecord, ...]
    pending_review: tuple[DigestRelation, ...]


def _within(scope: MeetingScope, since: datetime, until: datetime) -> bool:
    at = meeting_time(scope)
    return at is not None and since <= at < until


def _relations(
    scopes: Sequence[MeetingScope],
    record_path_for: Callable[[str], Path],
    records: dict[str, DecisionRecord],
) -> list[tuple[DigestRelation, str]]:
    curated_found: dict[tuple[str, str], tuple[DigestRelation, str]] = {}
    suggested_found: dict[tuple[str, str], tuple[DigestRelation, str]] = {}
    for scope in scopes:
        path = record_path_for(scope.meeting_id)
        curated = read_lineage(scope, path).lineage
        for comparison in curated.comparisons if curated is not None else ():
            earlier = records.get(comparison.earlier_record_id)
            later = records.get(comparison.later_record_id)
            if (
                earlier is not None
                and later is not None
                and curated is not None
                and curated.scope_matches(later.scope)
                and (earlier.source_fingerprint, later.source_fingerprint)
                == (comparison.earlier_fingerprint, comparison.later_fingerprint)
            ):
                relation = DigestRelation(comparison.relationship, earlier, later, "owner_curated")
                curated_found[earlier.record_id, later.record_id] = (relation, "curated")
        suggested = read_suggestions(scope, path).document
        if suggested is None:
            continue
        for suggestion in suggested.suggestions:
            if suggestion_state(suggested, suggestion, records) != "current":
                continue
            review = suggestion.review.state
            if review == "rejected":
                continue
            relation = DigestRelation(
                suggestion.relationship,
                records[suggestion.earlier_record_id],
                records[suggestion.later_record_id],
                "owner_accepted" if review == "accepted" else "machine_suggested",
            )
            suggested_found[suggestion.earlier_record_id, suggestion.later_record_id] = (
                relation,
                review,
            )
    return [
        *curated_found.values(),
        *(found for pair, found in suggested_found.items() if pair not in curated_found),
    ]


def build_digest(
    scopes: Sequence[MeetingScope],
    record_path_for: Callable[[str], Path],
    since: datetime,
    until: datetime,
) -> DecisionDigest:
    register = build_register(scopes, record_path_for, RegisterQuery())
    records = {record.record_id: record for record in register.records}
    window = tuple(scope for scope in scopes if _within(scope, since, until))
    in_window = {scope.meeting_id for scope in window}
    relations = [
        (relation, state)
        for relation, state in _relations(scopes, record_path_for, records)
        if relation.later.scope.meeting_id in in_window
    ]
    settled = [relation for relation, state in relations if state in ("curated", "accepted")]
    return DecisionDigest(
        since=since,
        until=until,
        meetings=tuple(sorted(window, key=lambda scope: scope.created_at)),
        records=tuple(
            record for record in register.records if record.scope.meeting_id in in_window
        ),
        changes=tuple(
            relation for relation in settled if relation.relationship == "potential_supersession"
        ),
        conflicts=tuple(
            relation
            for relation, _state in relations
            if relation.relationship == "potential_contradiction"
        ),
        needs_owner=tuple(
            record
            for record in register.records
            if record.scope.meeting_id in in_window and record.status == "needs_owner"
        ),
        pending_review=tuple(relation for relation, state in relations if state == "pending"),
    )

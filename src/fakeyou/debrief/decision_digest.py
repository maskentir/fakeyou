from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from fakeyou.debrief.lineage import Relationship, meeting_time
from fakeyou.debrief.register import (
    DecisionRecord,
    MeetingScope,
    RegisterQuery,
    build_register,
)
from fakeyou.debrief.stored_relations import StoredRelation, load_stored_relations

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


def _digest_source(relation: StoredRelation) -> tuple[ChangeSource, str] | None:
    if relation.origin == "curated":
        return "owner_curated", "curated"
    if relation.review == "rejected":
        return None
    if relation.review == "accepted":
        return "owner_accepted", "accepted"
    return "machine_suggested", "pending"


def _relations(
    scopes: Sequence[MeetingScope],
    record_path_for: Callable[[str], Path],
    records: dict[str, DecisionRecord],
) -> list[tuple[DigestRelation, str]]:
    curated_found: dict[tuple[str, str], tuple[DigestRelation, str]] = {}
    suggested_found: dict[tuple[str, str], tuple[DigestRelation, str]] = {}
    load = load_stored_relations(scopes, record_path_for, records)
    for relation in load.relations:
        sourced = _digest_source(relation)
        if sourced is None:
            continue
        source, state = sourced
        digest = DigestRelation(relation.relationship, relation.earlier, relation.later, source)
        pair = (relation.earlier.record_id, relation.later.record_id)
        if relation.origin == "curated":
            curated_found[pair] = (digest, state)
        else:
            suggested_found[pair] = (digest, state)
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

import base64
import binascii
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, StringConstraints, ValidationError

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.debrief.debrief import SERVABLE_DEBRIEF
from fakeyou.debrief.decision_digest import ChangeSource
from fakeyou.debrief.lineage import (
    WINDOW_MEETINGS,
    WINDOW_RECORDS,
    LineageAvailability,
    Relationship,
    meeting_time,
)
from fakeyou.debrief.register import (
    DecisionRecord,
    DecisionRegister,
    MeetingScope,
    RegisterQuery,
    build_register,
    short_digest,
)
from fakeyou.debrief.stored_relations import (
    StoredRelation,
    StoredRelationLoad,
    load_stored_relations,
)

AgeBucket = Literal["0_7", "8_30", "31_90", "over_90", "unknown"]
LinkReview = Literal["curated", "pending", "accepted"]
RelationStatus = Literal["partial"]

_SUPERSESSION = "potential_supersession"
_CONTRADICTION = "potential_contradiction"

_BUCKET_ORDER: tuple[AgeBucket, ...] = ("over_90", "31_90", "8_30", "0_7", "unknown")

_RELATION_RANK = {
    "potential_contradiction": 0,
    "potential_supersession": 1,
    "related_discussion": 2,
    "no_established_relationship": 3,
}

_NEEDS_OWNER = "needs_owner"
_CURRENT_CLAIMS = "current_claims"
_UNCLEAR = "unclear"
_CHANGES = "changes"
_CONFLICTS = "conflicts"
_PENDING_REVIEW = "pending_review"


@dataclass(frozen=True, slots=True)
class AgedRecord:
    record: DecisionRecord
    age_days: int | None
    age_bucket: AgeBucket
    may_be_replaced_by_record_ids: tuple[str, ...]
    may_replace_record_ids: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class BucketCount:
    bucket: AgeBucket
    total: int


@dataclass(frozen=True, slots=True)
class RecordSection:
    total: int
    subtotals: tuple[BucketCount, ...]
    items: tuple[AgedRecord, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class IntelligenceRelation:
    relationship: Relationship
    earlier: DecisionRecord
    later: DecisionRecord
    source: ChangeSource
    review: LinkReview
    suggestion_id: str | None
    sidecar_revision: str | None
    stored_at: datetime


@dataclass(frozen=True, slots=True)
class RelationSection:
    total_links: int
    items: tuple[IntelligenceRelation, ...]
    next_cursor: str | None


@dataclass(frozen=True, slots=True)
class RecordsCoverage:
    meetings: int
    available: int
    source_expired: int
    stale: int
    missing: int
    invalid: int
    unknown_meeting_time: int
    future_meeting_time: int
    source_limitations: tuple[str, ...]
    complete: bool


@dataclass(frozen=True, slots=True)
class SidecarCoverage:
    meeting_id: str
    twin_id: str
    curated: LineageAvailability
    suggestions: LineageAvailability


@dataclass(frozen=True, slots=True)
class RelationsCoverage:
    meetings: int
    sidecars: tuple[SidecarCoverage, ...]
    curated_available: int
    curated_missing: int
    curated_invalid: int
    suggestions_available: int
    suggestions_missing: int
    suggestions_invalid: int
    current: int
    invalidated: int
    unresolved: int
    pending: int
    accepted: int
    rejected: int
    displayed_elsewhere: int
    lineage_enabled: bool
    comparison_window_meetings: int
    comparison_window_records: int
    status: RelationStatus


@dataclass(frozen=True, slots=True)
class DecisionIntelligence:
    as_of: datetime
    since: datetime
    needs_owner: RecordSection
    current_claims: RecordSection
    unclear: RecordSection
    changes: RelationSection
    conflicts: RelationSection
    pending_review: RelationSection
    records: RecordsCoverage
    relations: RelationsCoverage


class IntelligenceCursor(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    after: tuple[str, ...]
    query: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
    results: Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]

    def encode(self) -> str:
        return base64.urlsafe_b64encode(self.model_dump_json().encode("utf-8")).decode("ascii")

    @classmethod
    def decode(cls, cursor: str) -> "IntelligenceCursor":
        try:
            return cls.model_validate_json(base64.urlsafe_b64decode(cursor.encode("ascii")))
        except (binascii.Error, UnicodeError, ValidationError):
            raise FakeYouError(
                ErrorCode.INPUT_INVALID, reason="intelligence_cursor_invalid"
            ) from None


def _age(as_of: datetime, record: DecisionRecord) -> tuple[int | None, AgeBucket]:
    at = meeting_time(record.scope)
    if at is None:
        return None, "unknown"
    days = max(0, (as_of - at).days)
    if days <= 7:
        return days, "0_7"
    if days <= 30:
        return days, "8_30"
    if days <= 90:
        return days, "31_90"
    return days, "over_90"


def _position(record: DecisionRecord) -> tuple[str, str, str]:
    return (
        record.scope.created_at,
        record.scope.meeting_id,
        f"{record.index:010d}",
    )


def _record_key(item: AgedRecord) -> tuple[str, ...]:
    record = item.record
    return (
        str(_BUCKET_ORDER.index(item.age_bucket)),
        *_position(record),
        record.record_id,
    )


def _tiebreak(link: StoredRelation) -> str:
    if link.suggestion_id is not None:
        return link.suggestion_id
    return f"curated:{link.earlier.record_id}:{link.later.record_id}"


def _relation_key(link: StoredRelation) -> tuple[str, ...]:
    return (
        *_position(link.later),
        *_position(link.earlier),
        str(_RELATION_RANK[link.relationship]),
        _tiebreak(link),
    )


def _query_fingerprint(
    scopes: Sequence[MeetingScope], since: datetime, as_of: datetime, limit: int
) -> str:
    return short_digest(
        [
            sorted(
                (scope.owner_id, scope.twin_id, scope.meeting_id, scope.created_at)
                for scope in scopes
            ),
            since.isoformat(),
            as_of.isoformat(),
            limit,
        ]
    )


def _paginate[T](
    ordered: Sequence[T],
    key_of: Callable[[T], tuple[str, ...]],
    cursor: str | None,
    limit: int,
    query: str,
) -> tuple[tuple[T, ...], str | None]:
    keys = [key_of(item) for item in ordered]
    results = short_digest([list(key) for key in keys])
    start = 0
    if cursor is not None:
        decoded = IntelligenceCursor.decode(cursor)
        if decoded.query != query:
            raise FakeYouError(ErrorCode.INPUT_INVALID, reason="intelligence_cursor_query_mismatch")
        if decoded.results != results:
            raise FakeYouError(ErrorCode.INPUT_INVALID, reason="intelligence_cursor_stale")
        try:
            start = keys.index(decoded.after) + 1
        except ValueError:
            raise FakeYouError(
                ErrorCode.INPUT_INVALID, reason="intelligence_cursor_stale"
            ) from None
    page = ordered[start : start + limit]
    if start + limit >= len(ordered):
        return tuple(page), None
    shown = keys[start + limit - 1]
    return tuple(page), IntelligenceCursor(after=shown, query=query, results=results).encode()


def _settled(link: StoredRelation) -> bool:
    return link.origin == "curated" or link.review == "accepted"


def _later_in_window(link: StoredRelation, since: datetime, as_of: datetime) -> bool:
    at = meeting_time(link.later.scope)
    return at is not None and since <= at < as_of


def _view_link(link: StoredRelation) -> IntelligenceRelation:
    if link.origin == "curated":
        source: ChangeSource = "owner_curated"
        review: LinkReview = "curated"
    elif link.review == "accepted":
        source = "owner_accepted"
        review = "accepted"
    else:
        source = "machine_suggested"
        review = "pending"
    return IntelligenceRelation(
        relationship=link.relationship,
        earlier=link.earlier,
        later=link.later,
        source=source,
        review=review,
        suggestion_id=link.suggestion_id,
        sidecar_revision=link.sidecar_revision,
        stored_at=link.stored_at,
    )


def _record_section(
    items: Sequence[AgedRecord], cursor: str | None, limit: int, query: str
) -> RecordSection:
    ordered = sorted(items, key=_record_key)
    page, following = _paginate(ordered, _record_key, cursor, limit, query)
    subtotals = tuple(
        BucketCount(
            bucket=bucket,
            total=sum(1 for item in items if item.age_bucket == bucket),
        )
        for bucket in _BUCKET_ORDER
    )
    return RecordSection(total=len(items), subtotals=subtotals, items=page, next_cursor=following)


def _relation_section(
    links: Sequence[StoredRelation],
    order: Literal["newest", "oldest"],
    cursor: str | None,
    limit: int,
    query: str,
) -> RelationSection:
    ranked = sorted(links, key=lambda link: (_RELATION_RANK[link.relationship], _tiebreak(link)))
    by_earlier = sorted(ranked, key=lambda link: _position(link.earlier))
    if order == "newest":
        ordered = sorted(by_earlier, key=lambda link: _position(link.later), reverse=True)
    else:
        ordered = sorted(by_earlier, key=lambda link: _position(link.later))
    page, following = _paginate(ordered, _relation_key, cursor, limit, query)
    return RelationSection(
        total_links=len(ordered),
        items=tuple(_view_link(link) for link in page),
        next_cursor=following,
    )


def _records_coverage(
    scopes: Sequence[MeetingScope],
    register: DecisionRegister,
    as_of: datetime,
) -> RecordsCoverage:
    limitations: list[str] = []
    for coverage in register.meetings:
        for limitation in coverage.source_limitations:
            if limitation not in limitations:
                limitations.append(limitation)
    unknown = 0
    future = 0
    for scope in scopes:
        at = meeting_time(scope)
        if at is None:
            unknown += 1
        elif at > as_of:
            future += 1
    counts = {
        "available": 0,
        "source_expired": 0,
        "stale": 0,
        "missing": 0,
        "invalid": 0,
    }
    for coverage in register.meetings:
        counts[coverage.debrief] += 1
    servable = all(coverage.debrief in SERVABLE_DEBRIEF for coverage in register.meetings)
    timed = all((at := meeting_time(scope)) is not None and not at > as_of for scope in scopes)
    return RecordsCoverage(
        meetings=len(scopes),
        available=counts["available"],
        source_expired=counts["source_expired"],
        stale=counts["stale"],
        missing=counts["missing"],
        invalid=counts["invalid"],
        unknown_meeting_time=unknown,
        future_meeting_time=future,
        source_limitations=tuple(sorted(limitations)),
        complete=len(scopes) > 0 and servable and timed,
    )


def _relations_coverage(
    scopes: Sequence[MeetingScope],
    load: StoredRelationLoad,
    *,
    lineage_enabled: bool,
) -> RelationsCoverage:
    curated: dict[str, int] = {"available": 0, "missing": 0, "invalid": 0}
    suggested: dict[str, int] = {"available": 0, "missing": 0, "invalid": 0}
    for lineage_source in load.curated:
        curated[lineage_source.availability] += 1
    for suggestion_source in load.suggested:
        suggested[suggestion_source.availability] += 1
    review: dict[str, int] = {"pending": 0, "accepted": 0, "rejected": 0}
    displayed_elsewhere = 0
    for link in load.relations:
        if link.origin == "suggested":
            review[link.review] += 1
        if link.relationship not in (_SUPERSESSION, _CONTRADICTION) and link.review in (
            "curated",
            "accepted",
        ):
            displayed_elsewhere += 1
    return RelationsCoverage(
        meetings=len(scopes),
        sidecars=tuple(
            SidecarCoverage(
                meeting_id=scope.meeting_id,
                twin_id=scope.twin_id,
                curated=curated_source.availability,
                suggestions=suggested_source.availability,
            )
            for scope, curated_source, suggested_source in zip(
                scopes, load.curated, load.suggested, strict=True
            )
        ),
        curated_available=curated["available"],
        curated_missing=curated["missing"],
        curated_invalid=curated["invalid"],
        suggestions_available=suggested["available"],
        suggestions_missing=suggested["missing"],
        suggestions_invalid=suggested["invalid"],
        current=len(load.relations),
        invalidated=load.invalidated,
        unresolved=load.unresolved,
        pending=review["pending"],
        accepted=review["accepted"],
        rejected=review["rejected"],
        displayed_elsewhere=displayed_elsewhere,
        lineage_enabled=lineage_enabled,
        comparison_window_meetings=WINDOW_MEETINGS,
        comparison_window_records=WINDOW_RECORDS,
        status="partial",
    )


def _aged(
    records: Sequence[DecisionRecord],
    replaced_by: Mapping[str, tuple[str, ...]],
    replaces: Mapping[str, tuple[str, ...]],
    as_of: datetime,
) -> list[AgedRecord]:
    aged: list[AgedRecord] = []
    for record in records:
        age_days, age_bucket = _age(as_of, record)
        aged.append(
            AgedRecord(
                record=record,
                age_days=age_days,
                age_bucket=age_bucket,
                may_be_replaced_by_record_ids=replaced_by.get(record.record_id, ()),
                may_replace_record_ids=replaces.get(record.record_id, ()),
            )
        )
    return aged


@dataclass(frozen=True, slots=True)
class IntelligenceRequest:
    since: datetime
    as_of: datetime
    lineage_enabled: bool
    limit: int
    cursors: Mapping[str, str | None]


def build_intelligence(
    scopes: Sequence[MeetingScope],
    record_path_for: Callable[[str], Path],
    request: IntelligenceRequest,
) -> DecisionIntelligence:
    since = request.since
    as_of = request.as_of
    limit = request.limit
    cursors = request.cursors
    if since >= as_of:
        raise FakeYouError(ErrorCode.INPUT_INVALID, reason="intelligence_window_empty")
    register = build_register(scopes, record_path_for, RegisterQuery())
    records = {record.record_id: record for record in register.records}
    load = load_stored_relations(scopes, record_path_for, records)
    settled = [
        link for link in load.relations if link.relationship == _SUPERSESSION and _settled(link)
    ]
    replaced_lists: dict[str, list[str]] = {}
    replaces_lists: dict[str, list[str]] = {}
    for link in settled:
        replaced_lists.setdefault(link.earlier.record_id, []).append(link.later.record_id)
        replaces_lists.setdefault(link.later.record_id, []).append(link.earlier.record_id)
    replaced_by = {key: tuple(sorted(ids)) for key, ids in replaced_lists.items()}
    replaces = {key: tuple(sorted(ids)) for key, ids in replaces_lists.items()}
    query = _query_fingerprint(scopes, since, as_of, limit)
    need = [record for record in register.records if record.status == "needs_owner"]
    current = [record for record in register.records if record.status in ("stated", "proposed")]
    unclear = [record for record in register.records if record.status == "uncertain"]
    changes = [link for link in settled if _later_in_window(link, since, as_of)]
    conflicts = [
        link
        for link in load.relations
        if link.relationship == _CONTRADICTION
        and link.review != "rejected"
        and _later_in_window(link, since, as_of)
    ]
    pending = [
        link for link in load.relations if link.origin == "suggested" and link.review == "pending"
    ]
    return DecisionIntelligence(
        as_of=as_of,
        since=since,
        needs_owner=_record_section(
            _aged(need, replaced_by, replaces, as_of),
            cursors.get(_NEEDS_OWNER),
            limit,
            query,
        ),
        current_claims=_record_section(
            _aged(current, replaced_by, replaces, as_of),
            cursors.get(_CURRENT_CLAIMS),
            limit,
            query,
        ),
        unclear=_record_section(
            _aged(unclear, replaced_by, replaces, as_of),
            cursors.get(_UNCLEAR),
            limit,
            query,
        ),
        changes=_relation_section(changes, "newest", cursors.get(_CHANGES), limit, query),
        conflicts=_relation_section(conflicts, "newest", cursors.get(_CONFLICTS), limit, query),
        pending_review=_relation_section(
            pending, "oldest", cursors.get(_PENDING_REVIEW), limit, query
        ),
        records=_records_coverage(scopes, register, as_of),
        relations=_relations_coverage(scopes, load, lineage_enabled=request.lineage_enabled),
    )

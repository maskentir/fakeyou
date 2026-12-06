from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, Self

from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    model_validator,
)

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import IDENTIFIER_BODY
from fakeyou.debrief.lineage import (
    MAX_COMPARISONS,
    Direction,
    LineageAvailability,
    RecordLineage,
    Relationship,
    lineage_revision,
    read_lineage,
    record_lineage,
    same_twin,
    strictly_earlier,
)
from fakeyou.debrief.lineage_classifier import AbstainReason, PromptVersion, ValidatorVersion
from fakeyou.debrief.lineage_retrieval import Retrieval
from fakeyou.debrief.register import (
    DecisionRecord,
    DecisionRegister,
    MeetingScope,
    RegisterPosition,
    RegisterQuery,
    build_register,
    short_digest,
)
from fakeyou.persistence.files import write_atomically
from fakeyou.persistence.ingestion_status import RecordLockError, record_lock
from fakeyou.persistence.layout import MeetingDir

SUGGESTIONS_SCHEMA_VERSION = "decision_lineage_suggestions/v1"

SuggestedRelationship = Literal[
    "related_discussion", "potential_contradiction", "potential_supersession"
]
ReviewState = Literal["pending", "accepted", "rejected"]
SuggestionState = Literal["current", "invalidated", "unresolved"]

_Digest = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{32}$")]
_Identifier = Annotated[str, StringConstraints(pattern=rf"^{IDENTIFIER_BODY}$", max_length=128)]
_Text = Annotated[str, StringConstraints(min_length=1, max_length=200)]
_STRICT = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class ClassifierIdentity(BaseModel):
    model_config = _STRICT

    provider: _Text
    model: _Text
    prompt_version: PromptVersion
    validator_version: ValidatorVersion
    retrieval: Retrieval


class SuggestionReview(BaseModel):
    model_config = _STRICT

    state: ReviewState
    reviewed_at: AwareDatetime | None = None

    @model_validator(mode="after")
    def only_a_decided_review_has_a_time(self) -> Self:
        if (self.state == "pending") != (self.reviewed_at is None):
            raise ValueError("a review time belongs to an accepted or rejected suggestion only")
        return self


PENDING = SuggestionReview(state="pending")


class Suggestion(BaseModel):
    model_config = _STRICT

    suggestion_id: _Digest
    earlier_record_id: _Digest
    earlier_meeting_id: _Identifier
    earlier_fingerprint: _Digest
    later_record_id: _Digest
    later_fingerprint: _Digest
    relationship: SuggestedRelationship
    earlier_evidence: tuple[_Text, ...]
    later_evidence: tuple[_Text, ...]
    review: SuggestionReview = PENDING


def _stored_id(owner_id: str, twin_id: str, suggestion: Suggestion) -> str:
    return short_digest(
        [
            SUGGESTIONS_SCHEMA_VERSION,
            owner_id,
            twin_id,
            suggestion.earlier_record_id,
            suggestion.earlier_fingerprint,
            suggestion.later_record_id,
            suggestion.later_fingerprint,
            suggestion.relationship,
        ]
    )


def suggestion_for(
    scope: MeetingScope,
    earlier: DecisionRecord,
    later: DecisionRecord,
    relationship: SuggestedRelationship,
    evidence: tuple[tuple[str, ...], tuple[str, ...]],
) -> Suggestion:
    unbound = Suggestion(
        suggestion_id="0" * 32,
        earlier_record_id=earlier.record_id,
        earlier_meeting_id=earlier.scope.meeting_id,
        earlier_fingerprint=earlier.source_fingerprint,
        later_record_id=later.record_id,
        later_fingerprint=later.source_fingerprint,
        relationship=relationship,
        earlier_evidence=evidence[0],
        later_evidence=evidence[1],
    )
    return unbound.model_copy(
        update={"suggestion_id": _stored_id(scope.owner_id, scope.twin_id, unbound)}
    )


class LineageSuggestions(BaseModel):
    model_config = _STRICT

    schema_version: Literal["decision_lineage_suggestions/v1"]
    owner_id: _Identifier
    twin_id: _Identifier
    meeting_id: _Identifier
    generated_at: AwareDatetime
    classifier: ClassifierIdentity
    suggestions: Annotated[tuple[Suggestion, ...], Field(max_length=MAX_COMPARISONS)]
    abstained: dict[AbstainReason, Annotated[int, Field(ge=1)]]
    unrelated: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def every_suggestion_is_distinct_bound_and_spans_two_meetings(self) -> Self:
        pairs = [(item.earlier_record_id, item.later_record_id) for item in self.suggestions]
        if len(set(pairs)) != len(pairs):
            raise ValueError("a pair is suggested more than once")
        for item in self.suggestions:
            if item.earlier_meeting_id == self.meeting_id:
                raise ValueError("a suggestion must span two meetings")
            if item.suggestion_id != _stored_id(self.owner_id, self.twin_id, item):
                raise ValueError("a suggestion id does not match its content")
        return self

    def scope_matches(self, scope: MeetingScope) -> bool:
        return (self.owner_id, self.twin_id, self.meeting_id) == (
            scope.owner_id,
            scope.twin_id,
            scope.meeting_id,
        )


@dataclass(frozen=True, slots=True)
class SuggestionSource:
    scope: MeetingScope
    availability: LineageAvailability
    document: LineageSuggestions | None
    revision: str | None


@dataclass(frozen=True, slots=True)
class SuggestionEntry:
    suggestion_id: str
    relationship: Relationship
    direction: Direction
    earlier: DecisionRecord
    later: DecisionRecord
    earlier_evidence: tuple[str, ...]
    later_evidence: tuple[str, ...]
    review: SuggestionReview
    classifier: ClassifierIdentity
    generated_at: datetime
    revision: str

    @property
    def other(self) -> DecisionRecord:
        return self.later if self.direction == "outgoing" else self.earlier

    @property
    def position(self) -> RegisterPosition:
        return self.other.position


@dataclass(frozen=True, slots=True)
class SuggestionAccounting:
    pending: int
    accepted: int
    rejected: int
    invalidated: int
    unresolved: int


@dataclass(frozen=True, slots=True)
class SuggestionCoverage:
    scope: MeetingScope
    availability: LineageAvailability
    revision: str | None


@dataclass(frozen=True, slots=True)
class RecordSuggestions:
    entries: tuple[SuggestionEntry, ...]
    accounting: SuggestionAccounting
    meetings: tuple[SuggestionCoverage, ...]


@dataclass(frozen=True, slots=True)
class RecordView:
    lineage: RecordLineage
    suggestions: RecordSuggestions


def suggestions_path(record_path: Path) -> Path:
    return MeetingDir.from_record_path(record_path).lineage_suggestions


def publish_suggestions(record_path: Path, document: LineageSuggestions) -> str:
    raw = document.model_dump_json().encode("utf-8")
    write_atomically(suggestions_path(record_path), raw)
    return lineage_revision(raw)


def read_suggestions(scope: MeetingScope, record_path: Path) -> SuggestionSource:
    try:
        raw = suggestions_path(record_path).read_bytes()
    except FileNotFoundError:
        return SuggestionSource(scope, "missing", None, None)
    revision = lineage_revision(raw)
    try:
        document = LineageSuggestions.model_validate_json(raw)
    except ValidationError:
        return SuggestionSource(scope, "invalid", None, revision)
    if not document.scope_matches(scope):
        return SuggestionSource(scope, "invalid", None, revision)
    return SuggestionSource(scope, "available", document, revision)


def suggestion_state(
    document: LineageSuggestions, suggestion: Suggestion, records: dict[str, DecisionRecord]
) -> SuggestionState:
    earlier = records.get(suggestion.earlier_record_id)
    later = records.get(suggestion.later_record_id)
    if (
        earlier is None
        or later is None
        or earlier.scope.meeting_id != suggestion.earlier_meeting_id
        or not document.scope_matches(later.scope)
        or not same_twin(earlier.scope, later.scope)
    ):
        return "unresolved"
    if (earlier.source_fingerprint, later.source_fingerprint) != (
        suggestion.earlier_fingerprint,
        suggestion.later_fingerprint,
    ) or not strictly_earlier(earlier.scope, later.scope):
        return "invalidated"
    return "current"


def record_suggestions(
    target: DecisionRecord, register: DecisionRegister, sources: Sequence[SuggestionSource]
) -> RecordSuggestions:
    records = {record.record_id: record for record in register.records}
    entries: list[SuggestionEntry] = []
    tally: Counter[str] = Counter()
    for source in sources:
        document = source.document
        if document is None or source.revision is None or not same_twin(source.scope, target.scope):
            continue
        for suggestion in document.suggestions:
            if target.record_id not in (suggestion.earlier_record_id, suggestion.later_record_id):
                continue
            state = suggestion_state(document, suggestion, records)
            if state != "current":
                tally[state] += 1
                continue
            tally[suggestion.review.state] += 1
            entries.append(
                SuggestionEntry(
                    suggestion_id=suggestion.suggestion_id,
                    relationship=suggestion.relationship,
                    direction="outgoing"
                    if target.record_id == suggestion.earlier_record_id
                    else "incoming",
                    earlier=records[suggestion.earlier_record_id],
                    later=records[suggestion.later_record_id],
                    earlier_evidence=suggestion.earlier_evidence,
                    later_evidence=suggestion.later_evidence,
                    review=suggestion.review,
                    classifier=document.classifier,
                    generated_at=document.generated_at,
                    revision=source.revision,
                )
            )
    return RecordSuggestions(
        entries=tuple(sorted(entries, key=lambda entry: entry.position)),
        accounting=SuggestionAccounting(
            pending=tally["pending"],
            accepted=tally["accepted"],
            rejected=tally["rejected"],
            invalidated=tally["invalidated"],
            unresolved=tally["unresolved"],
        ),
        meetings=tuple(
            SuggestionCoverage(source.scope, source.availability, source.revision)
            for source in sources
        ),
    )


def load_record_view(
    scopes: Sequence[MeetingScope],
    record_path_for: Callable[[str], Path],
    record_id: str,
) -> RecordView:
    register = build_register(scopes, record_path_for, RegisterQuery())
    target = next((item for item in register.records if item.record_id == record_id), None)
    if target is None:
        raise FakeYouError(ErrorCode.API_NOT_FOUND)
    twin_scopes = [scope for scope in scopes if same_twin(scope, target.scope)]
    return RecordView(
        lineage=record_lineage(
            target,
            register,
            [read_lineage(scope, record_path_for(scope.meeting_id)) for scope in twin_scopes],
        ),
        suggestions=record_suggestions(
            target,
            register,
            [read_suggestions(scope, record_path_for(scope.meeting_id)) for scope in twin_scopes],
        ),
    )


@dataclass(frozen=True, slots=True)
class ReviewTally:
    classifier: ClassifierIdentity
    relationship: SuggestedRelationship
    accepted: int
    rejected: int
    pending: int
    stale: int

    @property
    def acceptance(self) -> float | None:
        reviewed = self.accepted + self.rejected
        return self.accepted / reviewed if reviewed else None


@dataclass(frozen=True, slots=True)
class ReviewStatistics:
    tallies: tuple[ReviewTally, ...]
    meetings: int
    unreadable: int


def review_statistics(
    scopes: Sequence[MeetingScope], record_path_for: Callable[[str], Path]
) -> ReviewStatistics:
    register = build_register(scopes, record_path_for, RegisterQuery())
    records = {record.record_id: record for record in register.records}
    counts: dict[tuple[ClassifierIdentity, SuggestedRelationship], Counter[str]] = {}
    sources = [read_suggestions(scope, record_path_for(scope.meeting_id)) for scope in scopes]
    for source in sources:
        document = source.document
        if document is None:
            continue
        for suggestion in document.suggestions:
            tally = counts.setdefault((document.classifier, suggestion.relationship), Counter())
            review = suggestion.review.state
            current = suggestion_state(document, suggestion, records) == "current"
            tally[review if review != "pending" or current else "stale"] += 1
    return ReviewStatistics(
        tallies=tuple(
            ReviewTally(
                classifier=classifier,
                relationship=relationship,
                accepted=tally["accepted"],
                rejected=tally["rejected"],
                pending=tally["pending"],
                stale=tally["stale"],
            )
            for (classifier, relationship), tally in sorted(
                counts.items(),
                key=lambda item: (
                    item[0][0].model,
                    item[0][0].prompt_version,
                    item[0][0].validator_version,
                    item[0][1],
                ),
            )
        ),
        meetings=sum(source.document is not None for source in sources),
        unreadable=sum(source.availability == "invalid" for source in sources),
    )


ReviewDecision = Literal["accepted", "rejected"]
ReviewOutcome = Literal["reviewed", "unchanged"]


class SuggestionReviewRequest(BaseModel):
    model_config = _STRICT

    review: ReviewDecision
    replaces: _Digest


@dataclass(frozen=True, slots=True)
class ReviewCommand:
    meeting_id: str
    suggestion_id: str
    request: SuggestionReviewRequest
    reviewed_at: datetime


@dataclass(frozen=True, slots=True)
class ReviewReceipt:
    meeting_id: str
    suggestion_id: str
    review: SuggestionReview
    revision: str
    outcome: ReviewOutcome


def _rejected(reason: str) -> FakeYouError:
    return FakeYouError(ErrorCode.INPUT_INVALID, reason=reason)


def _current_document(
    scope: MeetingScope, record_path: Path, replaces: str
) -> tuple[LineageSuggestions, str]:
    source = read_suggestions(scope, record_path)
    if source.availability == "missing":
        raise FakeYouError(ErrorCode.API_NOT_FOUND)
    if source.document is None or source.revision is None:
        raise _rejected("lineage_suggestions_invalid")
    if replaces != source.revision:
        raise FakeYouError(
            ErrorCode.DECISION_LINEAGE_REVISION_STALE,
            meeting_id=scope.meeting_id,
            revision=source.revision,
            expected=replaces,
        )
    return source.document, source.revision


def _review_locked(
    scopes: Sequence[MeetingScope],
    record_path_for: Callable[[str], Path],
    scope: MeetingScope,
    command: ReviewCommand,
) -> ReviewReceipt:
    record_path = record_path_for(scope.meeting_id)
    document, revision = _current_document(scope, record_path, command.request.replaces)
    position = next(
        (
            index
            for index, item in enumerate(document.suggestions)
            if item.suggestion_id == command.suggestion_id
        ),
        None,
    )
    if position is None:
        raise FakeYouError(ErrorCode.API_NOT_FOUND)
    suggestion = document.suggestions[position]
    register = build_register(scopes, record_path_for, RegisterQuery())
    records = {record.record_id: record for record in register.records}
    if suggestion_state(document, suggestion, records) != "current":
        raise _rejected("lineage_suggestion_not_current")
    if suggestion.review.state == command.request.review:
        return ReviewReceipt(
            scope.meeting_id, command.suggestion_id, suggestion.review, revision, "unchanged"
        )
    review = SuggestionReview(state=command.request.review, reviewed_at=command.reviewed_at)
    reviewed = list(document.suggestions)
    reviewed[position] = suggestion.model_copy(update={"review": review})
    published = publish_suggestions(
        record_path, document.model_copy(update={"suggestions": tuple(reviewed)})
    )
    return ReviewReceipt(scope.meeting_id, command.suggestion_id, review, published, "reviewed")


def review_suggestion(
    scopes: Sequence[MeetingScope],
    record_path_for: Callable[[str], Path],
    command: ReviewCommand,
) -> ReviewReceipt:
    scope = next((item for item in scopes if item.meeting_id == command.meeting_id), None)
    if scope is None:
        raise FakeYouError(ErrorCode.API_NOT_FOUND)
    try:
        with record_lock(record_path_for(command.meeting_id), purpose="lineage"):
            return _review_locked(scopes, record_path_for, scope, command)
    except RecordLockError as error:
        if error.code is not ErrorCode.RECORD_LOCKED:
            raise
        raise FakeYouError(
            ErrorCode.DECISION_LINEAGE_LOCKED, meeting_id=command.meeting_id
        ) from None

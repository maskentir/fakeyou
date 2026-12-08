import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, StringConstraints

from fakeyou.api.auth import Principal, require_owner
from fakeyou.api.limits import Spender
from fakeyou.api.sessions import SessionStore, now_iso, snapshot_store
from fakeyou.api.status import queued_jobs, require_jobs
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import IDENTIFIER_BODY, parse_session_id
from fakeyou.config.settings import Settings
from fakeyou.db.jobs import JobQueue
from fakeyou.debrief.debrief_schema import ItemKind, ItemStatus, SourceKind
from fakeyou.debrief.decision_answers import AnswerOutputInvalid, AnswerPorts, answer_question
from fakeyou.debrief.decision_digest import ChangeSource, DigestRelation, build_digest
from fakeyou.debrief.decision_intelligence import (
    AgedRecord,
    IntelligenceRelation,
    IntelligenceRequest,
    LinkReview,
    RecordSection,
    RelationSection,
    SidecarCoverage,
    build_intelligence,
)
from fakeyou.debrief.lineage import (
    Direction,
    LineageAccounting,
    LineageAvailability,
    LineageCoverage,
    LineageEntry,
    LineageImport,
    LineageMethod,
    LineageOutcome,
    Relationship,
    import_lineage,
)
from fakeyou.debrief.lineage_suggestions import (
    ClassifierIdentity,
    ReviewCommand,
    ReviewOutcome,
    ReviewState,
    ReviewStatistics,
    SuggestionAccounting,
    SuggestionCoverage,
    SuggestionEntry,
    SuggestionReviewRequest,
    load_record_view,
    review_statistics,
    review_suggestion,
)
from fakeyou.debrief.register import (
    Attribution,
    DebriefAvailability,
    DecisionRecord,
    MeetingCoverage,
    MeetingScope,
    RegisterEvidence,
    RegisterQuery,
    build_register,
    register_page,
    short_digest,
)
from fakeyou.observability.faults import capture_error
from fakeyou.orchestration.lineage_models import answer_ports
from fakeyou.persistence.record import meeting_record_path

_IDENTIFIER = rf"^{IDENTIFIER_BODY}$"
_Identifier = Annotated[str | None, Field(pattern=_IDENTIFIER, max_length=128)]


class DecisionFilter(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    meeting_id: _Identifier = None
    twin_id: _Identifier = None
    kind: ItemKind | None = None
    status: ItemStatus | None = None
    limit: Annotated[int, Field(ge=1, le=200)] = 50
    cursor: Annotated[str | None, Field(min_length=1, max_length=512)] = None

    def query(self) -> RegisterQuery:
        return RegisterQuery(
            meeting_id=self.meeting_id, twin_id=self.twin_id, kind=self.kind, status=self.status
        )


class IntelligenceFilter(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    since: AwareDatetime | None = None
    twin_id: _Identifier = None
    limit: Annotated[int, Field(ge=1, le=100)] = 20
    needs_owner_cursor: Annotated[str | None, Field(min_length=1, max_length=2048)] = None
    current_claims_cursor: Annotated[str | None, Field(min_length=1, max_length=2048)] = None
    unclear_cursor: Annotated[str | None, Field(min_length=1, max_length=2048)] = None
    changes_cursor: Annotated[str | None, Field(min_length=1, max_length=2048)] = None
    conflicts_cursor: Annotated[str | None, Field(min_length=1, max_length=2048)] = None
    pending_review_cursor: Annotated[str | None, Field(min_length=1, max_length=2048)] = None

    def cursors(self) -> dict[str, str | None]:
        return {
            "needs_owner": self.needs_owner_cursor,
            "current_claims": self.current_claims_cursor,
            "unclear": self.unclear_cursor,
            "changes": self.changes_cursor,
            "conflicts": self.conflicts_cursor,
            "pending_review": self.pending_review_cursor,
        }


class DecisionEvidenceView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    entry_id: str
    quote: str
    source_kind: SourceKind
    participant_id: str
    attribution: Attribution
    at: AwareDatetime

    @classmethod
    def of(cls, evidence: RegisterEvidence) -> "DecisionEvidenceView":
        return cls(
            entry_id=evidence.entry_id,
            quote=evidence.quote,
            source_kind=evidence.source_kind,
            participant_id=evidence.participant_id,
            attribution=evidence.attribution,
            at=evidence.at,
        )


class DecisionRecordView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    record_id: str
    owner_id: str
    twin_id: str
    meeting_id: str
    meeting_created_at: str
    kind: ItemKind
    status: ItemStatus
    text: str
    assignee_claim: str | None
    due_text: str | None
    authority: Literal["meeting_claim"]
    owner_approved: Literal[False]
    review_status: Literal["unreviewed"]
    generated_at: AwareDatetime
    evidence: tuple[DecisionEvidenceView, ...]

    @classmethod
    def of(cls, record: DecisionRecord) -> "DecisionRecordView":
        return cls(
            record_id=record.record_id,
            owner_id=record.scope.owner_id,
            twin_id=record.scope.twin_id,
            meeting_id=record.scope.meeting_id,
            meeting_created_at=record.scope.created_at,
            kind=record.kind,
            status=record.status,
            text=record.text,
            assignee_claim=record.assignee_claim,
            due_text=record.due_text,
            authority="meeting_claim",
            owner_approved=False,
            review_status="unreviewed",
            generated_at=record.generated_at,
            evidence=tuple(DecisionEvidenceView.of(item) for item in record.evidence),
        )


class MeetingCoverageView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    meeting_id: str
    twin_id: str
    meeting_created_at: str
    debrief: DebriefAvailability
    record_count: int
    source_limitations: tuple[str, ...]

    @classmethod
    def of(cls, coverage: MeetingCoverage) -> "MeetingCoverageView":
        return cls(
            meeting_id=coverage.scope.meeting_id,
            twin_id=coverage.scope.twin_id,
            meeting_created_at=coverage.scope.created_at,
            debrief=coverage.debrief,
            record_count=coverage.record_count,
            source_limitations=coverage.source_limitations,
        )


class DecisionRegisterView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    records: tuple[DecisionRecordView, ...]
    meetings: tuple[MeetingCoverageView, ...]
    next_cursor: str | None


class LineageFilter(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    limit: Annotated[int, Field(ge=1, le=200)] = 50
    cursor: Annotated[str | None, Field(min_length=1, max_length=512)] = None


class LineageComparisonView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    relation_id: str
    relationship: Relationship
    direction: Direction
    earlier_record_id: str
    later_record_id: str
    other: DecisionRecordView
    method: LineageMethod
    imported_at: AwareDatetime
    authority: Literal["derived_candidate"]
    review_status: Literal["unreviewed"]
    owner_approved: Literal[False]

    @classmethod
    def of(cls, entry: LineageEntry) -> "LineageComparisonView":
        return cls(
            relation_id=entry.relation_id,
            relationship=entry.relationship,
            direction=entry.direction,
            earlier_record_id=entry.earlier.record_id,
            later_record_id=entry.later.record_id,
            other=DecisionRecordView.of(entry.other),
            method=entry.method,
            imported_at=entry.imported_at,
            authority="derived_candidate",
            review_status="unreviewed",
            owner_approved=False,
        )


class LineageAccountingView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    related_discussion: int
    potential_contradiction: int
    potential_supersession: int
    no_established_relationship: int
    unresolved: int
    invalidated: int
    not_compared: int

    @classmethod
    def of(cls, accounting: LineageAccounting) -> "LineageAccountingView":
        return cls.model_validate(accounting, from_attributes=True)


class LineageSuggestionView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    suggestion_id: str
    relationship: Relationship
    direction: Direction
    earlier_record_id: str
    later_record_id: str
    other: DecisionRecordView
    earlier_evidence: tuple[str, ...]
    later_evidence: tuple[str, ...]
    method: Literal["machine_suggested"]
    classifier: ClassifierIdentity
    generated_at: AwareDatetime
    revision: str
    review_status: ReviewState
    reviewed_at: AwareDatetime | None
    authority: Literal["derived_candidate"]
    owner_approved: Literal[False]

    @classmethod
    def of(cls, entry: SuggestionEntry) -> "LineageSuggestionView":
        return cls(
            suggestion_id=entry.suggestion_id,
            relationship=entry.relationship,
            direction=entry.direction,
            earlier_record_id=entry.earlier.record_id,
            later_record_id=entry.later.record_id,
            other=DecisionRecordView.of(entry.other),
            earlier_evidence=entry.earlier_evidence,
            later_evidence=entry.later_evidence,
            method="machine_suggested",
            classifier=entry.classifier,
            generated_at=entry.generated_at,
            revision=entry.revision,
            review_status=entry.review.state,
            reviewed_at=entry.review.reviewed_at,
            authority="derived_candidate",
            owner_approved=False,
        )


class SuggestionAccountingView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    pending: int
    accepted: int
    rejected: int
    invalidated: int
    unresolved: int

    @classmethod
    def of(cls, accounting: SuggestionAccounting) -> "SuggestionAccountingView":
        return cls.model_validate(accounting, from_attributes=True)


class LineageMeetingView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    meeting_id: str
    meeting_created_at: str
    debrief: DebriefAvailability
    lineage: LineageAvailability
    lineage_revision: str | None
    suggestions: LineageAvailability
    suggestions_revision: str | None
    source_limitations: tuple[str, ...]

    @classmethod
    def of(
        cls, coverage: LineageCoverage, suggestions: SuggestionCoverage | None
    ) -> "LineageMeetingView":
        return cls(
            meeting_id=coverage.scope.meeting_id,
            meeting_created_at=coverage.scope.created_at,
            debrief=coverage.debrief,
            lineage=coverage.lineage,
            lineage_revision=coverage.lineage_revision,
            suggestions=suggestions.availability if suggestions is not None else "missing",
            suggestions_revision=suggestions.revision if suggestions is not None else None,
            source_limitations=coverage.source_limitations,
        )


class DecisionLineageView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    record: DecisionRecordView
    comparisons: tuple[LineageComparisonView, ...]
    accounting: LineageAccountingView
    suggestions: tuple[LineageSuggestionView, ...]
    suggestion_accounting: SuggestionAccountingView
    meetings: tuple[LineageMeetingView, ...]
    next_cursor: str | None


class LineageImported(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    meeting_id: str
    twin_id: str
    method: LineageMethod
    imported_at: AwareDatetime
    comparisons: int
    revision: str
    outcome: LineageOutcome


class LineageQueued(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    meeting_id: str
    status: Literal["queued"]
    job_id: int


class SuggestionReviewed(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    meeting_id: str
    suggestion_id: str
    review_status: ReviewState
    reviewed_at: AwareDatetime | None
    revision: str
    outcome: ReviewOutcome
    owner_approved: Literal[False]


router = APIRouter(prefix="/v1/decisions", tags=["decisions"])

_Owner = Annotated[Principal, Depends(require_owner)]
_Snapshots = Annotated[SessionStore, Depends(snapshot_store)]


async def _scopes(store: SessionStore, owner_id: str) -> list[MeetingScope]:
    return [
        MeetingScope(
            owner_id=snapshot.owner_id,
            twin_id=snapshot.twin_id,
            meeting_id=snapshot.meeting_id,
            created_at=snapshot.created_at,
        )
        for snapshot in await store.list_for(owner_id)
        if snapshot.owner_id == owner_id
    ]


def _record_paths(request: Request) -> Callable[[str], Path]:
    settings: Settings = request.app.state.settings
    return lambda meeting: meeting_record_path(
        settings.paths.record_dir, parse_session_id(meeting, field="meeting_id")
    )


def _now(request: Request) -> datetime:
    factory = request.app.state.deps.now_iso
    return datetime.fromisoformat(factory() if factory is not None else now_iso())


@router.get("", response_model=DecisionRegisterView)
async def list_decisions(
    request: Request,
    principal: _Owner,
    store: _Snapshots,
    filters: Annotated[DecisionFilter, Query()],
) -> DecisionRegisterView:
    owner_id = principal.owner_id
    register = await asyncio.to_thread(
        build_register, await _scopes(store, owner_id), _record_paths(request), filters.query()
    )
    page = register_page(
        register.records,
        cursor=filters.cursor,
        limit=filters.limit,
        query=filters.query().fingerprint(owner_id),
    )
    return DecisionRegisterView(
        records=tuple(DecisionRecordView.of(record) for record in page.records),
        meetings=tuple(MeetingCoverageView.of(coverage) for coverage in register.meetings),
        next_cursor=page.next_cursor,
    )


@router.get("/{record_id}/lineage", response_model=DecisionLineageView)
async def read_decision_lineage(
    request: Request,
    principal: _Owner,
    store: _Snapshots,
    record_id: str,
    filters: Annotated[LineageFilter, Query()],
) -> DecisionLineageView:
    owner_id = principal.owner_id
    view = await asyncio.to_thread(
        load_record_view, await _scopes(store, owner_id), _record_paths(request), record_id
    )
    lineage, suggestions = view.lineage, view.suggestions
    suggested = {coverage.scope.meeting_id: coverage for coverage in suggestions.meetings}
    page = register_page(
        lineage.entries,
        cursor=filters.cursor,
        limit=filters.limit,
        query=short_digest(["lineage", owner_id, record_id]),
    )
    return DecisionLineageView(
        record=DecisionRecordView.of(lineage.record),
        comparisons=tuple(LineageComparisonView.of(entry) for entry in page.records),
        accounting=LineageAccountingView.of(lineage.accounting),
        suggestions=tuple(LineageSuggestionView.of(entry) for entry in suggestions.entries),
        suggestion_accounting=SuggestionAccountingView.of(suggestions.accounting),
        meetings=tuple(
            LineageMeetingView.of(coverage, suggested.get(coverage.scope.meeting_id))
            for coverage in lineage.meetings
        ),
        next_cursor=page.next_cursor,
    )


@router.put("/lineage/{meeting_id}", response_model=LineageImported)
async def import_decision_lineage(
    request: Request,
    principal: _Owner,
    store: _Snapshots,
    meeting_id: str,
    document: LineageImport,
) -> LineageImported:
    owner_id = principal.owner_id
    if document.meeting_id != meeting_id:
        raise FakeYouError(ErrorCode.INPUT_INVALID, reason="lineage_scope_mismatch")
    publication = await asyncio.to_thread(
        import_lineage,
        await _scopes(store, owner_id),
        _record_paths(request),
        document,
        owner_id=owner_id,
        imported_at=_now(request),
    )
    lineage = publication.lineage
    return LineageImported(
        meeting_id=lineage.meeting_id,
        twin_id=lineage.twin_id,
        method=lineage.method,
        imported_at=lineage.imported_at,
        comparisons=len(lineage.comparisons),
        revision=publication.revision,
        outcome=publication.outcome,
    )


@dataclass(frozen=True, slots=True)
class OwnerRecords:
    scopes: list[MeetingScope]
    record_path_for: Callable[[str], Path]
    now: datetime


async def owner_records(request: Request, principal: _Owner, store: _Snapshots) -> OwnerRecords:
    return OwnerRecords(
        await _scopes(store, principal.owner_id), _record_paths(request), _now(request)
    )


@router.post("/lineage/{meeting_id}/suggestions/{suggestion_id}", response_model=SuggestionReviewed)
async def review_lineage_suggestion(
    owner: Annotated[OwnerRecords, Depends(owner_records)],
    meeting_id: str,
    suggestion_id: str,
    review: SuggestionReviewRequest,
) -> SuggestionReviewed:
    receipt = await asyncio.to_thread(
        review_suggestion,
        owner.scopes,
        owner.record_path_for,
        ReviewCommand(meeting_id, suggestion_id, review, owner.now),
    )
    return SuggestionReviewed(
        meeting_id=receipt.meeting_id,
        suggestion_id=receipt.suggestion_id,
        review_status=receipt.review.state,
        reviewed_at=receipt.review.reviewed_at,
        revision=receipt.revision,
        outcome=receipt.outcome,
        owner_approved=False,
    )


@router.post("/lineage/{meeting_id}/suggest", status_code=202, response_model=LineageQueued)
async def suggest_decision_lineage(
    request: Request,
    owner: Annotated[OwnerRecords, Depends(owner_records)],
    meeting_id: str,
    queue: Annotated[JobQueue | None, Depends(queued_jobs)],
    spender: Spender,
) -> LineageQueued:
    if not any(scope.meeting_id == meeting_id for scope in owner.scopes):
        raise FakeYouError(ErrorCode.API_NOT_FOUND)
    settings: Settings = request.app.state.settings
    if not settings.lineage.enabled:
        raise FakeYouError(ErrorCode.DECISION_LINEAGE_DISABLED)
    jobs = require_jobs(queue)
    await spender.spend("lineage")
    job_id = await jobs.defer_lineage(meeting_id=meeting_id)
    return LineageQueued(meeting_id=meeting_id, status="queued", job_id=job_id)


@router.post("/lineage/{meeting_id}/approval-flags", status_code=202, response_model=LineageQueued)
async def backfill_decision_approval_flags(
    request: Request,
    owner: Annotated[OwnerRecords, Depends(owner_records)],
    meeting_id: str,
    queue: Annotated[JobQueue | None, Depends(queued_jobs)],
    spender: Spender,
) -> LineageQueued:
    if not any(scope.meeting_id == meeting_id for scope in owner.scopes):
        raise FakeYouError(ErrorCode.API_NOT_FOUND)
    settings: Settings = request.app.state.settings
    if not settings.lineage.enabled:
        raise FakeYouError(ErrorCode.DECISION_LINEAGE_DISABLED)
    jobs = require_jobs(queue)
    await spender.spend("lineage")
    job_id = await jobs.defer_approval_backfill(meeting_id=meeting_id)
    return LineageQueued(meeting_id=meeting_id, status="queued", job_id=job_id)


class ReviewTallyView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str
    model: str
    prompt_version: str
    validator_version: str
    retrieval: str
    relationship: str
    accepted: int
    rejected: int
    pending: int
    stale: int
    acceptance_rate: float | None


class LineageReviewStatistics(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    meetings_with_suggestions: int
    unreadable_suggestion_files: int
    tallies: tuple[ReviewTallyView, ...]

    @classmethod
    def of(cls, statistics: ReviewStatistics) -> "LineageReviewStatistics":
        return cls(
            meetings_with_suggestions=statistics.meetings,
            unreadable_suggestion_files=statistics.unreadable,
            tallies=tuple(
                ReviewTallyView(
                    **tally.classifier.model_dump(),
                    relationship=tally.relationship,
                    accepted=tally.accepted,
                    rejected=tally.rejected,
                    pending=tally.pending,
                    stale=tally.stale,
                    acceptance_rate=tally.acceptance,
                )
                for tally in statistics.tallies
            ),
        )


@router.get("/lineage/review-statistics", response_model=LineageReviewStatistics)
async def read_lineage_review_statistics(
    owner: Annotated[OwnerRecords, Depends(owner_records)],
) -> LineageReviewStatistics:
    statistics = await asyncio.to_thread(review_statistics, owner.scopes, owner.record_path_for)
    return LineageReviewStatistics.of(statistics)


class DecisionQuestion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=500)]


class AnswerStatementView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    text: str
    record_ids: tuple[str, ...]


class DecisionAnswerView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question: str
    status: Literal["answered", "no_evidence"]
    statements: tuple[AnswerStatementView, ...]
    records: tuple[DecisionRecordView, ...]
    owner_approved: Literal[False]


def decision_answer_ports(request: Request) -> AnswerPorts:
    cached: AnswerPorts | None = getattr(request.app.state, "answer_ports", None)
    if cached is not None:
        return cached
    try:
        ports = answer_ports(request.app.state.settings)
    except FakeYouError:
        raise FakeYouError(
            ErrorCode.PROVIDER_UNAVAILABLE, reason="decision answers are not configured"
        ) from None
    request.app.state.answer_ports = ports
    return ports


@router.post("/ask", response_model=DecisionAnswerView)
async def ask_decisions(
    owner: Annotated[OwnerRecords, Depends(owner_records)],
    body: DecisionQuestion,
    ports: Annotated[AnswerPorts, Depends(decision_answer_ports)],
    spender: Spender,
) -> DecisionAnswerView:
    await spender.spend("answer")
    answer, error = await capture_error(
        partial(answer_question, owner.scopes, owner.record_path_for, body.question, ports)
    )
    if isinstance(error, FakeYouError):
        raise error
    if error is not None or answer is None:
        reason = (
            "the answer model returned unusable output"
            if isinstance(error, AnswerOutputInvalid)
            else f"decision answers failed ({type(error).__name__})"
        )
        raise FakeYouError(ErrorCode.PROVIDER_UNAVAILABLE, reason=reason)
    return DecisionAnswerView(
        question=answer.question,
        status=answer.status,
        statements=tuple(
            AnswerStatementView(text=statement.text, record_ids=statement.record_ids)
            for statement in answer.statements
        ),
        records=tuple(DecisionRecordView.of(record) for record in answer.records),
        owner_approved=False,
    )


DIGEST_DAYS = 7


class DigestMeetingView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    meeting_id: str
    twin_id: str
    meeting_created_at: str


class DigestRelationView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    relationship: Relationship
    source: Literal["owner_curated", "owner_accepted", "machine_suggested"]
    earlier: DecisionRecordView
    later: DecisionRecordView

    @classmethod
    def of(cls, relation: DigestRelation) -> "DigestRelationView":
        return cls(
            relationship=relation.relationship,
            source=relation.source,
            earlier=DecisionRecordView.of(relation.earlier),
            later=DecisionRecordView.of(relation.later),
        )


class DecisionDigestView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    since: AwareDatetime
    until: AwareDatetime
    meetings: tuple[DigestMeetingView, ...]
    records: tuple[DecisionRecordView, ...]
    changes: tuple[DigestRelationView, ...]
    conflicts: tuple[DigestRelationView, ...]
    needs_owner: tuple[DecisionRecordView, ...]
    pending_review: tuple[DigestRelationView, ...]
    owner_approved: Literal[False]


@router.get("/digest", response_model=DecisionDigestView)
async def read_decision_digest(
    owner: Annotated[OwnerRecords, Depends(owner_records)],
    since: Annotated[AwareDatetime | None, Query()] = None,
    until: Annotated[AwareDatetime | None, Query()] = None,
) -> DecisionDigestView:
    end = until or owner.now
    start = since or end - timedelta(days=DIGEST_DAYS)
    if start >= end:
        raise FakeYouError(ErrorCode.INPUT_INVALID, reason="digest_window_empty")
    digest = await asyncio.to_thread(build_digest, owner.scopes, owner.record_path_for, start, end)
    return DecisionDigestView(
        since=digest.since,
        until=digest.until,
        meetings=tuple(
            DigestMeetingView(
                meeting_id=scope.meeting_id,
                twin_id=scope.twin_id,
                meeting_created_at=scope.created_at,
            )
            for scope in digest.meetings
        ),
        records=tuple(DecisionRecordView.of(record) for record in digest.records),
        changes=tuple(DigestRelationView.of(relation) for relation in digest.changes),
        conflicts=tuple(DigestRelationView.of(relation) for relation in digest.conflicts),
        needs_owner=tuple(DecisionRecordView.of(record) for record in digest.needs_owner),
        pending_review=tuple(DigestRelationView.of(relation) for relation in digest.pending_review),
        owner_approved=False,
    )


class AgedRecordView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    record_id: str
    owner_id: str
    twin_id: str
    meeting_id: str
    meeting_created_at: str
    kind: ItemKind
    status: ItemStatus
    text: str
    assignee_claim: str | None
    due_text: str | None
    authority: Literal["meeting_claim"]
    owner_approved: Literal[False]
    review_status: Literal["unreviewed"]
    generated_at: AwareDatetime
    evidence: tuple[DecisionEvidenceView, ...]
    age_days: int | None
    age_bucket: Literal["0_7", "8_30", "31_90", "over_90", "unknown"]
    may_be_replaced_by_record_ids: tuple[str, ...]
    may_replace_record_ids: tuple[str, ...]

    @classmethod
    def of(cls, item: AgedRecord) -> "AgedRecordView":
        return cls(
            **DecisionRecordView.of(item.record).model_dump(),
            age_days=item.age_days,
            age_bucket=item.age_bucket,
            may_be_replaced_by_record_ids=item.may_be_replaced_by_record_ids,
            may_replace_record_ids=item.may_replace_record_ids,
        )


class BucketCountView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    bucket: Literal["0_7", "8_30", "31_90", "over_90", "unknown"]
    total: int


class RecordSectionView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    total: int
    subtotals: tuple[BucketCountView, ...]
    items: tuple[AgedRecordView, ...]
    next_cursor: str | None

    @classmethod
    def of(cls, section: RecordSection) -> "RecordSectionView":
        return cls(
            total=section.total,
            subtotals=tuple(
                BucketCountView(bucket=item.bucket, total=item.total) for item in section.subtotals
            ),
            items=tuple(AgedRecordView.of(item) for item in section.items),
            next_cursor=section.next_cursor,
        )


class IntelligenceRelationView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    relationship: Relationship
    source: ChangeSource
    review: LinkReview
    earlier: DecisionRecordView
    later: DecisionRecordView
    suggestion_id: str | None
    sidecar_revision: str | None
    stored_at: AwareDatetime

    @classmethod
    def of(cls, relation: IntelligenceRelation) -> "IntelligenceRelationView":
        return cls(
            relationship=relation.relationship,
            source=relation.source,
            review=relation.review,
            earlier=DecisionRecordView.of(relation.earlier),
            later=DecisionRecordView.of(relation.later),
            suggestion_id=relation.suggestion_id,
            sidecar_revision=relation.sidecar_revision,
            stored_at=relation.stored_at,
        )


class RelationSectionView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    total_links: int
    items: tuple[IntelligenceRelationView, ...]
    next_cursor: str | None

    @classmethod
    def of(cls, section: RelationSection) -> "RelationSectionView":
        return cls(
            total_links=section.total_links,
            items=tuple(IntelligenceRelationView.of(item) for item in section.items),
            next_cursor=section.next_cursor,
        )


class RecordsCoverageView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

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


class RelationSidecarView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    meeting_id: str
    twin_id: str
    curated: LineageAvailability
    suggestions: LineageAvailability

    @classmethod
    def of(cls, coverage: SidecarCoverage) -> "RelationSidecarView":
        return cls(
            meeting_id=coverage.meeting_id,
            twin_id=coverage.twin_id,
            curated=coverage.curated,
            suggestions=coverage.suggestions,
        )


class RelationsCoverageView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    meetings: int
    sidecars: tuple[RelationSidecarView, ...]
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
    status: Literal["partial"]


class DecisionIntelligenceView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    as_of: AwareDatetime
    since: AwareDatetime
    needs_owner: RecordSectionView
    current_claims: RecordSectionView
    unclear: RecordSectionView
    changes: RelationSectionView
    conflicts: RelationSectionView
    pending_review: RelationSectionView
    records: RecordsCoverageView
    relations: RelationsCoverageView
    owner_approved: Literal[False]


@router.get("/intelligence", response_model=DecisionIntelligenceView)
async def read_decision_intelligence(
    request: Request,
    owner: Annotated[OwnerRecords, Depends(owner_records)],
    filters: Annotated[IntelligenceFilter, Query()],
) -> DecisionIntelligenceView:
    end = owner.now
    start = filters.since or end - timedelta(days=DIGEST_DAYS)
    narrowed = [
        scope
        for scope in owner.scopes
        if filters.twin_id is None or scope.twin_id == filters.twin_id
    ]
    settings: Settings = request.app.state.settings
    view = await asyncio.to_thread(
        build_intelligence,
        narrowed,
        owner.record_path_for,
        IntelligenceRequest(
            since=start,
            as_of=end,
            lineage_enabled=settings.lineage.enabled,
            limit=filters.limit,
            cursors=filters.cursors(),
        ),
    )
    return DecisionIntelligenceView(
        as_of=view.as_of,
        since=view.since,
        needs_owner=RecordSectionView.of(view.needs_owner),
        current_claims=RecordSectionView.of(view.current_claims),
        unclear=RecordSectionView.of(view.unclear),
        changes=RelationSectionView.of(view.changes),
        conflicts=RelationSectionView.of(view.conflicts),
        pending_review=RelationSectionView.of(view.pending_review),
        records=RecordsCoverageView(
            meetings=view.records.meetings,
            available=view.records.available,
            source_expired=view.records.source_expired,
            stale=view.records.stale,
            missing=view.records.missing,
            invalid=view.records.invalid,
            unknown_meeting_time=view.records.unknown_meeting_time,
            future_meeting_time=view.records.future_meeting_time,
            source_limitations=view.records.source_limitations,
            complete=view.records.complete,
        ),
        relations=RelationsCoverageView(
            meetings=view.relations.meetings,
            sidecars=tuple(RelationSidecarView.of(item) for item in view.relations.sidecars),
            curated_available=view.relations.curated_available,
            curated_missing=view.relations.curated_missing,
            curated_invalid=view.relations.curated_invalid,
            suggestions_available=view.relations.suggestions_available,
            suggestions_missing=view.relations.suggestions_missing,
            suggestions_invalid=view.relations.suggestions_invalid,
            current=view.relations.current,
            invalidated=view.relations.invalidated,
            unresolved=view.relations.unresolved,
            pending=view.relations.pending,
            accepted=view.relations.accepted,
            rejected=view.relations.rejected,
            displayed_elsewhere=view.relations.displayed_elsewhere,
            lineage_enabled=view.relations.lineage_enabled,
            comparison_window_meetings=view.relations.comparison_window_meetings,
            comparison_window_records=view.relations.comparison_window_records,
            status="partial",
        ),
        owner_approved=False,
    )

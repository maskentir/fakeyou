import asyncio
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, Protocol, cast

from fastapi import APIRouter, Depends, Query, Request
from pydantic import AwareDatetime, BaseModel, ConfigDict

from fakeyou.api.auth import OwnerContext, Principal, owner_context, require_owner
from fakeyou.api.limits import Spender
from fakeyou.api.overrides import stage_overrides
from fakeyou.api.schemas import SessionSnapshot
from fakeyou.api.sessions import SessionStore, snapshot_store
from fakeyou.api.status import queued_jobs, require_jobs
from fakeyou.api.transport import shared_stream_transport
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import parse_session_id
from fakeyou.config.settings import Settings
from fakeyou.db.jobs import JobQueue
from fakeyou.debrief.chief_of_staff import BriefItem, build_brief
from fakeyou.debrief.debrief import (
    SERVABLE_DEBRIEF,
    DebriefStatus,
    debrief_report_status,
    read_debrief,
)
from fakeyou.debrief.debrief_schema import (
    DebriefReport,
    DebriefValidationError,
    ItemKind,
    ItemStatus,
    SourceKind,
)
from fakeyou.debrief.register import DebriefAvailability, MeetingScope, meeting_register
from fakeyou.observability.journal import journal_path
from fakeyou.observability.report import build_session_report, read_journal_with_corrupt
from fakeyou.observability.scorecard import score_session
from fakeyou.persistence.action_lifecycle import (
    LifecycleState,
    lifecycle_path,
    read_lifecycle,
    set_lifecycle_state,
)
from fakeyou.persistence.record import meeting_record_path

if TYPE_CHECKING:
    from fakeyou.api.app import ApiDeps


class DebriefOverrides(Protocol):
    async def store_overrides(
        self, scope: str, overrides: Mapping[str, str], *, ttl_seconds: float
    ) -> None: ...


class DebriefSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    force: bool


class DebriefQueued(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    meeting_id: str
    status: Literal["queued"]


class DebriefView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    status: DebriefStatus
    review_status: Literal["unreviewed"]
    cached: bool
    report: DebriefReport | None
    record_available: bool
    writing: bool
    job_id: int | None
    job_status: str | None


def _settings(request: Request) -> Settings:
    return cast(Settings, request.app.state.settings)


def _deps(request: Request) -> "ApiDeps":
    return cast("ApiDeps", request.app.state.deps)


def _overrides(request: Request) -> DebriefOverrides:
    factory = _deps(request).transport
    if factory is not None:
        return cast(DebriefOverrides, factory())
    return cast(DebriefOverrides, shared_stream_transport(request))


async def _owned_snapshot(
    store: SessionStore, meeting_id: str, principal: Principal
) -> SessionSnapshot:
    snapshot = await store.load(meeting_id)
    if snapshot is None or snapshot.owner_id != principal.owner_id:
        raise FakeYouError(ErrorCode.API_NOT_FOUND)
    return snapshot


def _record_path(request: Request, meeting_id: str) -> Path:
    return meeting_record_path(
        _settings(request).paths.record_dir, parse_session_id(meeting_id, field="meeting_id")
    )


def _served_report(record_path: Path) -> DebriefReport | None:
    try:
        return read_debrief(record_path)
    except DebriefValidationError:
        return None


router = APIRouter(prefix="/v1/sessions", tags=["debrief"])

_Owner = Annotated[Principal, Depends(require_owner)]
_Snapshots = Annotated[SessionStore, Depends(snapshot_store)]


async def _owned(meeting_id: str, principal: _Owner, store: _Snapshots) -> SessionSnapshot:
    return await _owned_snapshot(store, meeting_id, principal)


_Owned = Annotated[SessionSnapshot, Depends(_owned)]


@router.post("/{meeting_id}/debriefs", status_code=202, response_model=DebriefQueued)
async def submit_debrief(
    meeting_id: str,
    payload: DebriefSubmit,
    request: Request,
    _snapshot: _Owned,
    spender: Spender,
    queue: Annotated[JobQueue | None, Depends(queued_jobs)],
) -> DebriefQueued:
    jobs = require_jobs(queue)
    if not _record_path(request, meeting_id).is_file():
        raise FakeYouError(ErrorCode.DEBRIEF_RECORD_MISSING)
    if await jobs.debrief_in_flight(meeting_id):
        return DebriefQueued(meeting_id=meeting_id, status="queued")
    await spender.spend("debrief")
    await stage_overrides(_overrides(request), meeting_id, request.headers)
    await jobs.defer_debrief(meeting_id=meeting_id, force=payload.force)
    return DebriefQueued(meeting_id=meeting_id, status="queued")


@router.get("/{meeting_id}/debrief", response_model=DebriefView)
async def read_debrief_artifact(
    meeting_id: str,
    request: Request,
    _snapshot: _Owned,
    queue: Annotated[JobQueue | None, Depends(queued_jobs)],
) -> DebriefView:
    record_path = _record_path(request, meeting_id)
    report = _served_report(record_path)
    latest = await queue.latest_debrief_job(meeting_id) if queue is not None else None
    return DebriefView(
        status=debrief_report_status(record_path),
        review_status="unreviewed",
        cached=report is not None,
        report=report,
        record_available=record_path.is_file(),
        writing=queue is not None and await queue.debrief_in_flight(meeting_id),
        job_id=latest.id if latest is not None else None,
        job_status=latest.status if latest is not None else None,
    )


@router.get("/{meeting_id}/report")
async def read_session_report(
    meeting_id: str,
    request: Request,
    _snapshot: _Owned,
) -> dict[str, Any]:
    settings = _settings(request)
    session = parse_session_id(meeting_id, field="meeting_id")
    path = journal_path(settings.paths.journal_dir, session)
    if not path.exists():
        raise FakeYouError(
            ErrorCode.DIAGNOSTICS_JOURNAL_MISSING,
            meeting_id=meeting_id,
            path=path.name,
        )
    try:
        rows, corrupt = read_journal_with_corrupt(path)
        report = build_session_report(rows, corrupt_lines=corrupt)
    except OSError as error:
        raise FakeYouError(
            ErrorCode.DIAGNOSTICS_REPORT_FAILED, reason=type(error).__name__
        ) from error
    report["debrief"] = {
        "status": debrief_report_status(meeting_record_path(settings.paths.record_dir, session))
    }
    report["scorecard"] = score_session(report)
    return {"meeting_id": meeting_id, **report}


class ActionItemStateSubmit(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    state: LifecycleState


class ActionItemStateView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    record_id: str
    meeting_id: str
    state: LifecycleState
    updated_by: str
    updated_at: AwareDatetime


class BriefEvidenceView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    entry_id: str
    quote: str
    participant_id: str
    attribution: str
    source_kind: SourceKind
    at: AwareDatetime


class BriefItemView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    record_id: str
    meeting_id: str
    kind: ItemKind
    status: ItemStatus
    text: str
    assignee_claim: str | None
    due_text: str | None
    lifecycle_state: LifecycleState | None
    evidence: tuple[BriefEvidenceView, ...]


class BriefCoverageView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    meeting_id: str
    twin_id: str
    meeting_created_at: str
    debrief: DebriefAvailability
    record_count: int
    source_limitations: tuple[str, ...]


class ChiefOfStaffBriefView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    twin_id: str
    meeting_id: str | None
    action_items: tuple[BriefItemView, ...]
    decisions: tuple[BriefItemView, ...]
    open_questions: tuple[BriefItemView, ...]
    coverage: tuple[BriefCoverageView, ...]
    corrupt_meetings: tuple[str, ...]


def _now(request: Request) -> datetime:
    factory = request.app.state.deps.now_iso
    return datetime.fromisoformat(factory()) if factory is not None else datetime.now(UTC)


def _brief_item_view(item: BriefItem) -> BriefItemView:
    record = item.record
    return BriefItemView(
        record_id=record.record_id,
        meeting_id=record.scope.meeting_id,
        kind=record.kind,
        status=record.status,
        text=record.text,
        assignee_claim=record.assignee_claim,
        due_text=record.due_text,
        lifecycle_state=item.lifecycle_state,
        evidence=tuple(
            BriefEvidenceView(
                entry_id=evidence.entry_id,
                quote=evidence.quote,
                participant_id=evidence.participant_id,
                attribution=evidence.attribution,
                source_kind=evidence.source_kind,
                at=evidence.at,
            )
            for evidence in record.evidence
        ),
    )


@router.post("/{meeting_id}/action-items/{record_id}/state", response_model=ActionItemStateView)
async def set_action_item_state(
    payload: ActionItemStateSubmit,
    request: Request,
    record_id: str,
    snapshot: _Owned,
) -> ActionItemStateView:
    if re.fullmatch(r"[0-9a-f]{32}", record_id) is None:
        raise FakeYouError(ErrorCode.API_NOT_FOUND)
    record_path = _record_path(request, snapshot.meeting_id)
    scope = MeetingScope(
        owner_id=snapshot.owner_id,
        twin_id=snapshot.twin_id,
        meeting_id=snapshot.meeting_id,
        created_at=snapshot.created_at,
    )
    coverage, records = meeting_register(scope, record_path)
    if coverage.debrief not in SERVABLE_DEBRIEF:
        raise FakeYouError(ErrorCode.API_NOT_FOUND)
    if not any(
        record.record_id == record_id and record.kind == "action_item" for record in records
    ):
        raise FakeYouError(ErrorCode.API_NOT_FOUND)
    entry = await asyncio.to_thread(
        set_lifecycle_state,
        record_path,
        record_id,
        payload.state,
        updated_by=snapshot.owner_id,
        updated_at=_now(request),
    )
    return ActionItemStateView(
        record_id=record_id,
        meeting_id=snapshot.meeting_id,
        state=entry.state,
        updated_by=entry.updated_by,
        updated_at=entry.updated_at,
    )


brief_router = APIRouter(tags=["chief-of-staff"])


@brief_router.get("/v1/twins/{twin_id}/chief-of-staff-brief", response_model=ChiefOfStaffBriefView)
async def read_chief_of_staff_brief(
    request: Request,
    store: _Snapshots,
    owner: Annotated[OwnerContext, Depends(owner_context)],
    twin_id: str,
    meeting_id: Annotated[
        str | None,
        Query(
            description=(
                "Selected upcoming meeting to exclude from the brief; an id with no "
                "recorded session simply excludes nothing"
            )
        ),
    ] = None,
) -> ChiefOfStaffBriefView:
    await owner.require_twin(twin_id, allow_retired=True)
    scopes = [
        MeetingScope(
            owner_id=snapshot.owner_id,
            twin_id=snapshot.twin_id,
            meeting_id=snapshot.meeting_id,
            created_at=snapshot.created_at,
        )
        for snapshot in await store.list_for(owner.principal.owner_id)
        if snapshot.owner_id == owner.principal.owner_id and snapshot.twin_id == twin_id
    ]
    selected = (
        str(parse_session_id(meeting_id, field="meeting_id")) if meeting_id is not None else None
    )
    brief = await asyncio.to_thread(
        build_brief,
        scopes,
        lambda meeting: _record_path(request, meeting),
        twin_id=twin_id,
        meeting_id=selected,
        lifecycle_for=lambda meeting: (
            read_lifecycle(lifecycle_path(_record_path(request, meeting))).items
        ),
    )
    return ChiefOfStaffBriefView(
        twin_id=brief.twin_id,
        meeting_id=brief.meeting_id,
        action_items=tuple(_brief_item_view(item) for item in brief.action_items),
        decisions=tuple(_brief_item_view(item) for item in brief.decisions),
        open_questions=tuple(_brief_item_view(item) for item in brief.open_questions),
        coverage=tuple(
            BriefCoverageView(
                meeting_id=coverage.scope.meeting_id,
                twin_id=coverage.scope.twin_id,
                meeting_created_at=coverage.scope.created_at,
                debrief=coverage.debrief,
                record_count=coverage.record_count,
                source_limitations=coverage.source_limitations,
            )
            for coverage in brief.coverage
        ),
        corrupt_meetings=brief.corrupt_meetings,
    )

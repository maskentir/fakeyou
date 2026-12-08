from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal, Protocol, cast

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict

from fakeyou.api.auth import Principal, require_owner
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
from fakeyou.debrief.debrief import DebriefStatus, debrief_report_status, read_debrief
from fakeyou.debrief.debrief_schema import DebriefReport, DebriefValidationError
from fakeyou.observability.journal import journal_path
from fakeyou.observability.report import build_session_report, read_journal_with_corrupt
from fakeyou.observability.scorecard import score_session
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

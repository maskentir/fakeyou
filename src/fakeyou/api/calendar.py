import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Annotated, cast

from cryptography.fernet import InvalidToken, MultiFernet
from fastapi import APIRouter, Depends, Path, Request, Response
from pydantic import BaseModel, ConfigDict

from fakeyou.api.auth import OwnerContext, owner_context
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.db.accounts import AccountRepository, CalendarConnection
from fakeyou.db.calendar import CalendarMeetingRepository, CalendarMeetingStore

logger = logging.getLogger(__name__)


class CalendarView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    scopes: str
    connected_at: datetime
    auto_join: bool
    twin_id: str | None
    last_synced_at: datetime | None
    last_error: str | None

    @classmethod
    def of(cls, connection: CalendarConnection) -> "CalendarView":
        return cls(
            scopes=connection.scopes,
            connected_at=connection.connected_at,
            auto_join=connection.auto_join,
            twin_id=connection.twin_id,
            last_synced_at=connection.last_synced_at,
            last_error=connection.last_error,
        )


class CalendarPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)

    auto_join: bool
    twin_id: str | None = None


_Owner = Annotated[OwnerContext, Depends(owner_context)]

router = APIRouter(prefix="/v1/calendar", tags=["calendar"])


@router.get("", response_model=CalendarView)
async def read_calendar(owner: _Owner) -> CalendarView:
    connection = await owner.accounts.calendar(owner.principal.owner_id)
    if connection is None:
        raise FakeYouError(ErrorCode.CALENDAR_NOT_CONNECTED)
    return CalendarView.of(connection)


@router.put("", response_model=CalendarView)
async def set_calendar(body: CalendarPreferences, owner: _Owner) -> CalendarView:
    if body.twin_id is not None:
        await owner.require_twin(body.twin_id)
    connection = await owner.accounts.set_calendar(
        owner.principal.owner_id, auto_join=body.auto_join, twin_id=body.twin_id
    )
    return CalendarView.of(connection)


async def release_calendar(request: Request, accounts: AccountRepository, account_id: str) -> None:
    connection = await accounts.calendar(account_id)
    if connection is None:
        return
    cipher = cast("MultiFernet | None", request.app.state.token_cipher)
    revoke = cast("Callable[[str], Awaitable[None]]", request.app.state.grant_revoker)
    if cipher is not None:
        try:
            await revoke(cipher.decrypt(connection.refresh_token).decode())
        except InvalidToken:
            logger.warning("calendar token of %s no longer decrypts", account_id)
    await accounts.forget_calendar(account_id)


@router.delete("", status_code=204)
async def forget_calendar(request: Request, owner: _Owner) -> Response:
    await release_calendar(request, owner.accounts, owner.principal.owner_id)
    return Response(status_code=204)


class CalendarMeetingView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, from_attributes=True)

    event_id: str
    title: str
    meet_link: str
    starts_at: datetime
    ends_at: datetime
    skipped: bool
    attended: bool
    meeting_id: str | None
    outcome: str | None


async def calendar_meetings(request: Request) -> CalendarMeetingRepository:
    store = cast("CalendarMeetingStore | None", request.app.state.calendar_meetings)
    if store is None:
        raise FakeYouError(ErrorCode.DATABASE_UNREACHABLE)
    await store.require_current()
    return store


GOOGLE_EVENT_ID = r"^[A-Za-z0-9_-]{1,1024}$"
_Meetings = Annotated[CalendarMeetingRepository, Depends(calendar_meetings)]
_EventId = Annotated[str, Path(pattern=GOOGLE_EVENT_ID)]


@router.get("/meetings", response_model=list[CalendarMeetingView])
async def list_calendar_meetings(owner: _Owner, meetings: _Meetings) -> list[CalendarMeetingView]:
    upcoming = await meetings.upcoming(owner.principal.owner_id, datetime.now(UTC))
    return [CalendarMeetingView.model_validate(meeting) for meeting in upcoming]


@router.post("/meetings/{event_id}/skip", response_model=CalendarMeetingView)
async def skip_calendar_meeting(
    event_id: _EventId, owner: _Owner, meetings: _Meetings
) -> CalendarMeetingView:
    skipped = await meetings.set_skipped(
        owner.principal.owner_id, event_id, skipped=True, at=datetime.now(UTC)
    )
    return CalendarMeetingView.model_validate(skipped)


@router.post("/meetings/{event_id}/unskip", response_model=CalendarMeetingView)
async def unskip_calendar_meeting(
    event_id: _EventId, owner: _Owner, meetings: _Meetings
) -> CalendarMeetingView:
    kept = await meetings.set_skipped(
        owner.principal.owner_id, event_id, skipped=False, at=datetime.now(UTC)
    )
    return CalendarMeetingView.model_validate(kept)

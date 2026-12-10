from datetime import datetime
from typing import Protocol

import httpx
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError
from pydantic.alias_generators import to_camel

from fakeyou.catalog.config import ConfigKey
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import SignInSettings, require_secret
from fakeyou.db.calendar import CalendarEvent

GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_EVENTS_URL = "https://www.googleapis.com/calendar/v3/calendars/primary/events"
MEET_HOST = "meet.google.com"
PAGE_SIZE = 250
MAX_PAGES = 4


UNTITLED = "Untitled"


class _GoogleModel(BaseModel):
    model_config = ConfigDict(
        extra="ignore", frozen=True, alias_generator=to_camel, populate_by_name=True
    )


class _When(_GoogleModel):
    date_time: AwareDatetime | None = None


class _Person(_GoogleModel):
    is_self: bool = Field(default=False, alias="self")
    response_status: str | None = None


class _EntryPoint(_GoogleModel):
    entry_point_type: str
    uri: str


class _Conference(_GoogleModel):
    entry_points: list[_EntryPoint] = []


class _Event(_GoogleModel):
    id: str
    status: str = "confirmed"
    summary: str = ""
    start: _When
    end: _When
    hangout_link: str | None = None
    conference_data: _Conference | None = None
    organizer: _Person | None = None
    attendees: list[_Person] = []

    def meet_link(self) -> str | None:
        links = [self.hangout_link] if self.hangout_link else []
        if self.conference_data is not None:
            links += [
                entry.uri
                for entry in self.conference_data.entry_points
                if entry.entry_point_type == "video"
            ]
        return next((link for link in links if MEET_HOST in link), None)

    def attended(self) -> bool:
        if self.organizer is not None and self.organizer.is_self:
            return True
        return any(
            person.is_self and person.response_status == "accepted" for person in self.attendees
        )

    def kept(self) -> CalendarEvent | None:
        link = self.meet_link()
        starts, ends = self.start.date_time, self.end.date_time
        if self.status == "cancelled" or link is None or starts is None or ends is None:
            return None
        if self.declined():
            return None
        return CalendarEvent(
            self.id, self.summary or UNTITLED, link, starts, ends, attended=self.attended()
        )

    def declined(self) -> bool:
        return any(
            person.is_self and person.response_status == "declined" for person in self.attendees
        )


class _Page(_GoogleModel):
    items: list[_Event] = []
    next_page_token: str | None = None


class _Refusal(_GoogleModel):
    error: str = "unknown"


class _Refreshed(_GoogleModel):
    access_token: str


class CalendarSource(Protocol):
    async def events(
        self, refresh_token: str, starts: datetime, ends: datetime
    ) -> list[CalendarEvent]: ...


class GoogleCalendar:
    def __init__(
        self,
        sign_in: SignInSettings,
        timeout_seconds: float,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self._client_id = sign_in.google_client_id or ""
        self._client_secret = require_secret(
            sign_in.google_client_secret, ConfigKey.SIGN_IN_GOOGLE_CLIENT_SECRET
        )
        self._timeout = timeout_seconds
        self._transport = transport

    async def events(
        self, refresh_token: str, starts: datetime, ends: datetime
    ) -> list[CalendarEvent]:
        try:
            async with httpx.AsyncClient(
                timeout=self._timeout, transport=self._transport
            ) as client:
                token = await self._access_token(client, refresh_token)
                return await self._kept_events(client, token, starts, ends)
        except httpx.HTTPError as error:
            raise FakeYouError(
                ErrorCode.CALENDAR_SYNC_FAILED, reason=type(error).__name__
            ) from None
        except (ValidationError, ValueError):
            raise FakeYouError(
                ErrorCode.CALENDAR_SYNC_FAILED, reason="unexpected Google response"
            ) from None

    async def _access_token(self, client: httpx.AsyncClient, refresh_token: str) -> str:
        response = await client.post(
            GOOGLE_TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": self._client_id,
                "client_secret": self._client_secret,
            },
        )
        if response.status_code in (400, 401):
            refused = _Refusal.model_validate(response.json()).error
            reason = "calendar access revoked" if refused == "invalid_grant" else refused
            raise FakeYouError(
                ErrorCode.CALENDAR_SYNC_FAILED, reason=f"token refresh refused: {reason}"
            )
        response.raise_for_status()
        return _Refreshed.model_validate(response.json()).access_token

    async def _kept_events(
        self, client: httpx.AsyncClient, token: str, starts: datetime, ends: datetime
    ) -> list[CalendarEvent]:
        kept: list[CalendarEvent] = []
        page_token: str | None = None
        for _page in range(MAX_PAGES):
            params = {
                "singleEvents": "true",
                "orderBy": "startTime",
                "timeMin": starts.isoformat(),
                "timeMax": ends.isoformat(),
                "maxResults": str(PAGE_SIZE),
            }
            if page_token is not None:
                params["pageToken"] = page_token
            response = await client.get(
                GOOGLE_EVENTS_URL, params=params, headers={"Authorization": f"Bearer {token}"}
            )
            response.raise_for_status()
            page = _Page.model_validate(response.json())
            kept += [event for event in (item.kept() for item in page.items) if event]
            page_token = page.next_page_token
            if page_token is None:
                break
        return kept

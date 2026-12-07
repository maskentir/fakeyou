import asyncio
import hashlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import partial

from cryptography.fernet import InvalidToken, MultiFernet

from fakeyou.api.auth import OwnerContext, Principal
from fakeyou.api.google_calendar import CalendarSource
from fakeyou.api.limits import Allowance
from fakeyou.api.schemas import JoinProfile
from fakeyou.api.session_start import (
    OwnerModelSnapshots,
    SessionStarter,
    StartStamp,
    join_within_limits,
)
from fakeyou.catalog.errors import FakeYouError
from fakeyou.config.settings import Settings
from fakeyou.db.accounts import AccountRepository, CalendarConnection
from fakeyou.db.calendar import CalendarMeeting, CalendarMeetingRepository, SyncWindow
from fakeyou.db.session_status import SessionStatusRepository
from fakeyou.observability.faults import capture_error
from fakeyou.observability.trace import mint_trace_id

logger = logging.getLogger(__name__)

JOINED = "joined"
AUTO_JOIN_OFF = "auto_join_off"
NO_TWIN = "no_twin"
NO_JOIN_PROFILE = "no_join_profile"
TOKEN_UNREADABLE = "calendar token unreadable"


def calendar_meeting_id(meeting: CalendarMeeting) -> str:
    seed = f"{meeting.account_id}:{meeting.event_id}:{meeting.starts_at.isoformat()}"
    return "cal_" + hashlib.sha256(seed.encode()).hexdigest()[:32]


@dataclass(frozen=True, slots=True)
class Attendance:
    principal: Principal
    twin_id: str
    profile: JoinProfile


@dataclass(frozen=True, slots=True)
class SchedulerPorts:
    accounts: AccountRepository
    meetings: CalendarMeetingRepository
    sessions: SessionStatusRepository
    owner_models: OwnerModelSnapshots
    source: CalendarSource
    cipher: MultiFernet


@dataclass(frozen=True, slots=True)
class CalendarScheduler:
    settings: Settings
    ports: SchedulerPorts

    async def run_forever(self) -> None:
        while True:
            _ticked, error = await capture_error(partial(self.tick, datetime.now(UTC)))
            if error is not None:
                logger.error("calendar tick failed: %s", type(error).__name__, exc_info=error)
            await asyncio.sleep(self.settings.calendar.tick_seconds)

    async def tick(self, now: datetime) -> None:
        async with self.ports.meetings.leading() as leading:
            if not leading:
                return
            for connection in await self.ports.accounts.auto_join_calendars():
                await self._sync(connection, now)
            lead = timedelta(seconds=self.settings.calendar.join_lead_seconds)
            for meeting in await self.ports.meetings.due(now, lead):
                await self._start(meeting, now)

    async def _sync(self, connection: CalendarConnection, now: datetime) -> None:
        poll = timedelta(seconds=self.settings.calendar.poll_seconds)
        synced = connection.last_synced_at
        if synced is not None and connection.last_error is None and now - synced < poll:
            return
        window = SyncWindow(
            starts=now,
            ends=now + timedelta(hours=self.settings.calendar.lookahead_hours),
            at=now,
        )
        try:
            refresh_token = self.ports.cipher.decrypt(connection.refresh_token).decode()
            events = await self.ports.source.events(refresh_token, window.starts, window.ends)
        except InvalidToken:
            await self.ports.accounts.record_calendar_sync(
                connection.account_id, now, TOKEN_UNREADABLE
            )
            return
        except FakeYouError as error:
            await self.ports.accounts.record_calendar_sync(connection.account_id, now, str(error))
            return
        await self.ports.meetings.sync(connection.account_id, events, window)
        await self.ports.accounts.record_calendar_sync(connection.account_id, now, None)

    async def _start(self, meeting: CalendarMeeting, now: datetime) -> None:
        meeting_id: str | None = None
        try:
            attendance = await self._attendance(meeting)
            if isinstance(attendance, str):
                await self.ports.meetings.record(
                    meeting, meeting_id=None, outcome=attendance, at=now
                )
                return
            meeting_id = calendar_meeting_id(meeting)
            request = attendance.profile.request_for(
                link=meeting.meet_link,
                meeting_id=meeting_id,
                owner_id=attendance.principal.owner_id,
                twin_id=attendance.twin_id,
            )
            allowance = Allowance(
                OwnerContext(attendance.principal, self.ports.accounts), self.settings.limits
            )
            starter = SessionStarter(
                allowance,
                self.ports.sessions,
                self.ports.owner_models,
                self.settings.meeting.session_duration_seconds,
            )
            stamp = StartStamp(at=now.isoformat(), created=now, trace_id=mint_trace_id())
            await starter.start(request, stamp)
            await join_within_limits(allowance, self.ports.sessions, meeting_id, now)
        except FakeYouError as error:
            await self.ports.meetings.record(
                meeting, meeting_id=meeting_id, outcome=str(error.code), at=now
            )
            return
        await self.ports.meetings.record(meeting, meeting_id=meeting_id, outcome=JOINED, at=now)

    async def _attendance(self, meeting: CalendarMeeting) -> Attendance | str:
        accounts = self.ports.accounts
        connection = await accounts.calendar(meeting.account_id)
        account = await accounts.account(meeting.account_id)
        if connection is None or account is None or not connection.auto_join:
            return AUTO_JOIN_OFF
        if connection.twin_id is None:
            return NO_TWIN
        twin = await accounts.twin(connection.twin_id)
        if twin is None or twin.join_profile is None:
            return NO_JOIN_PROFILE
        profile = JoinProfile.stored(twin.twin_id, twin.join_profile)
        return Attendance(Principal.of(account), twin.twin_id, profile)

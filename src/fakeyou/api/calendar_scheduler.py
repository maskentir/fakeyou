import asyncio
import hashlib
import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from functools import partial

from cryptography.fernet import InvalidToken, MultiFernet

from fakeyou.api.auth import OwnerContext, Principal
from fakeyou.api.google_calendar import UNTITLED, CalendarSource
from fakeyou.api.limits import Allowance
from fakeyou.api.schemas import MEETING_TITLE_LENGTH, JoinProfile
from fakeyou.api.session_start import (
    OwnerModelSnapshots,
    SessionStarter,
    StartStamp,
    join_within_limits,
    live_window,
)
from fakeyou.catalog.errors import FakeYouError
from fakeyou.config.settings import Settings
from fakeyou.db.accounts import AccountRepository, CalendarConnection
from fakeyou.db.calendar import (
    CalendarMeeting,
    CalendarMeetingRepository,
    DueWindow,
    SyncWindow,
)
from fakeyou.db.session_status import SessionStatusRepository
from fakeyou.observability.faults import capture_error
from fakeyou.observability.trace import mint_trace_id

logger = logging.getLogger(__name__)

JOINED = "joined"
ENDED = "meeting_ended"
STOPPED = "stopped_by_owner"
AUTO_JOIN_OFF = "auto_join_off"
NO_TWIN = "no_twin"
NO_JOIN_PROFILE = "no_join_profile"
TOKEN_UNREADABLE = "calendar token unreadable"
SYNC_TIMED_OUT = "calendar sync timed out"
SYNC_BUDGET_FACTOR = 6


def _session_title(title: str) -> str | None:
    trimmed = title.strip()[:MEETING_TITLE_LENGTH]
    return trimmed if trimmed and trimmed != UNTITLED else None


def calendar_meeting_id(meeting: CalendarMeeting, twin_id: str) -> str:
    starts = int(meeting.starts_at.timestamp())
    seed = f"{meeting.account_id}:{meeting.event_id}:{starts}:{twin_id}"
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
    clock: Callable[[], datetime] = field(default=partial(datetime.now, UTC))

    async def run_forever(self) -> None:
        while True:
            _ticked, error = await capture_error(self.tick)
            if error is not None:
                logger.error("calendar tick failed: %s", type(error).__name__, exc_info=error)
            await asyncio.sleep(self.settings.calendar.tick_seconds)

    async def tick(self) -> None:
        async with self.ports.meetings.leading() as leading:
            if not leading:
                return
            await self._start_due(self.clock())
            for connection in await self.ports.accounts.auto_join_calendars():
                await self._isolated_sync(connection, self.clock())
                await self._start_due(self.clock())

    async def _start_due(self, now: datetime) -> None:
        calendar = self.settings.calendar
        window = DueWindow(
            now=now,
            lead=timedelta(seconds=calendar.join_lead_seconds),
            late=timedelta(seconds=calendar.late_join_seconds),
        )
        for meeting in await self.ports.meetings.due(window):
            _started, error = await capture_error(partial(self._start, meeting, now))
            if error is not None:
                reason = f"internal: {type(error).__name__}"
                await self.ports.meetings.record_outcome(meeting, reason, now)

    async def _isolated_sync(self, connection: CalendarConnection, now: datetime) -> None:
        poll = timedelta(seconds=self.settings.calendar.poll_seconds)
        attempted = connection.last_attempt_at
        if attempted is not None and now - attempted < poll:
            return
        budget = self.settings.calendar.request_timeout_seconds * SYNC_BUDGET_FACTOR
        _synced, error = await capture_error(
            partial(asyncio.wait_for, self._sync(connection, now), budget)
        )
        if error is None:
            return
        reason = (
            SYNC_TIMED_OUT
            if isinstance(error, TimeoutError)
            else f"internal: {type(error).__name__}"
        )
        await self.ports.accounts.record_calendar_sync(connection.account_id, now, reason)

    async def _sync(self, connection: CalendarConnection, now: datetime) -> None:
        late = timedelta(seconds=self.settings.calendar.late_join_seconds)
        window = SyncWindow(
            starts=now - late,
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
        attendance = await self._attendance(meeting)
        if isinstance(attendance, str):
            await self.ports.meetings.record_outcome(meeting, attendance, now)
            return
        meeting_id = await self._meeting_id(meeting, attendance.twin_id, now)
        if not await self.ports.meetings.claim(meeting, meeting_id, now):
            return
        try:
            outcome = await self._join(meeting, meeting_id, attendance, now)
        except FakeYouError as error:
            if await self.ports.sessions.get(meeting_id) is None:
                await self.ports.meetings.release(meeting, meeting_id, now)
            await self.ports.meetings.record_outcome(meeting, str(error.code), now)
            return
        await self.ports.meetings.settle(meeting, meeting_id, outcome, now)

    async def _meeting_id(self, meeting: CalendarMeeting, twin_id: str, now: datetime) -> str:
        previous = meeting.meeting_id
        if previous is None:
            return calendar_meeting_id(meeting, twin_id)
        sessions = self.ports.sessions
        status = await sessions.get(previous)
        if status is not None and status.admitted_at is not None:
            return previous
        if ((await sessions.payload(previous)) or {}).get("twin_id") == twin_id:
            return previous
        if status is not None:
            await sessions.desire(previous, "stopped", now)
        await self.ports.meetings.release(meeting, previous, now)
        return calendar_meeting_id(meeting, twin_id)

    async def _join(
        self, meeting: CalendarMeeting, meeting_id: str, attendance: Attendance, now: datetime
    ) -> str:
        sessions = self.ports.sessions
        allowance = Allowance(
            OwnerContext(attendance.principal, self.ports.accounts), self.settings.limits
        )
        existing = await sessions.get(meeting_id)
        if existing is not None and existing.terminal:
            return ENDED
        if existing is not None and existing.desired_state in ("joined", "stopped"):
            return JOINED if existing.desired_state == "joined" else STOPPED
        if existing is None:
            request = attendance.profile.request_for(
                link=meeting.meet_link,
                meeting_id=meeting_id,
                owner_id=attendance.principal.owner_id,
                twin_id=attendance.twin_id,
                title=_session_title(meeting.title),
            )
            starter = SessionStarter(
                allowance,
                sessions,
                self.ports.owner_models,
                self.settings.meeting.session_duration_seconds,
            )
            stamp = StartStamp(at=now.isoformat(), created=now, trace_id=mint_trace_id())
            await starter.start(request, stamp)
        await sessions.schedule(meeting_id, meeting.starts_at)
        window = live_window(now, self.settings.meeting.session_duration_seconds)
        await join_within_limits(allowance, sessions, meeting_id, window)
        return JOINED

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

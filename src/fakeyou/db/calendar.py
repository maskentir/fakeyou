from collections.abc import AsyncGenerator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import Select, and_, delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import RowMapping
from sqlalchemy.ext.asyncio import AsyncEngine

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import Settings
from fakeyou.db.engine import (
    configured_url,
    create_async_engine_for_url,
    database_reachable,
    require_url,
)
from fakeyou.db.schema import require_current_on
from fakeyou.db.tables import calendar_meetings

SCHEDULER_LOCK = 0x43414C454E444152


@dataclass(frozen=True, slots=True)
class CalendarEvent:
    event_id: str
    title: str
    meet_link: str
    starts_at: datetime
    ends_at: datetime


@dataclass(frozen=True, slots=True)
class CalendarMeeting:
    account_id: str
    event_id: str
    title: str
    meet_link: str
    starts_at: datetime
    ends_at: datetime
    skipped: bool
    meeting_id: str | None
    outcome: str | None
    updated_at: datetime


@dataclass(frozen=True, slots=True)
class SyncWindow:
    starts: datetime
    ends: datetime
    at: datetime


class CalendarMeetingRepository(Protocol):
    async def sync(
        self, account_id: str, events: Sequence[CalendarEvent], window: SyncWindow
    ) -> None: ...

    async def due(self, now: datetime, lead: timedelta) -> list[CalendarMeeting]: ...

    async def upcoming(self, account_id: str, now: datetime) -> list[CalendarMeeting]: ...

    async def record(
        self, meeting: CalendarMeeting, *, meeting_id: str | None, outcome: str, at: datetime
    ) -> None: ...

    async def set_skipped(
        self, account_id: str, event_id: str, *, skipped: bool, at: datetime
    ) -> CalendarMeeting: ...

    def leading(self) -> AbstractAsyncContextManager[bool]: ...


def _meeting(row: RowMapping) -> CalendarMeeting:
    return CalendarMeeting(
        account_id=row["account_id"],
        event_id=row["event_id"],
        title=row["title"],
        meet_link=row["meet_link"],
        starts_at=row["starts_at"],
        ends_at=row["ends_at"],
        skipped=row["skipped"],
        meeting_id=row["meeting_id"],
        outcome=row["outcome"],
        updated_at=row["updated_at"],
    )


class CalendarMeetingStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._schema_current = False

    async def close(self) -> None:
        await self._engine.dispose()

    async def require_current(self) -> None:
        if self._schema_current:
            return
        with database_reachable():
            async with self._engine.connect() as connection:
                await connection.run_sync(require_current_on)
        self._schema_current = True

    async def sync(
        self, account_id: str, events: Sequence[CalendarEvent], window: SyncWindow
    ) -> None:
        pending = calendar_meetings.c.meeting_id.is_(None) & calendar_meetings.c.outcome.is_(None)
        stale = delete(calendar_meetings).where(
            calendar_meetings.c.account_id == account_id,
            calendar_meetings.c.starts_at >= window.starts,
            calendar_meetings.c.starts_at < window.ends,
            calendar_meetings.c.event_id.not_in([event.event_id for event in events]),
            pending,
        )
        with database_reachable():
            async with self._engine.begin() as connection:
                await connection.execute(stale)
                for event in events:
                    values = {
                        "title": event.title,
                        "meet_link": event.meet_link,
                        "starts_at": event.starts_at,
                        "ends_at": event.ends_at,
                        "updated_at": window.at,
                    }
                    statement = (
                        insert(calendar_meetings)
                        .values(account_id=account_id, event_id=event.event_id, **values)
                        .on_conflict_do_update(
                            index_elements=["account_id", "event_id"], set_=values, where=pending
                        )
                    )
                    await connection.execute(statement)

    async def due(self, now: datetime, lead: timedelta) -> list[CalendarMeeting]:
        statement = (
            select(calendar_meetings)
            .where(
                calendar_meetings.c.starts_at <= now + lead,
                calendar_meetings.c.ends_at > now,
                calendar_meetings.c.meeting_id.is_(None),
                calendar_meetings.c.outcome.is_(None),
                ~calendar_meetings.c.skipped,
            )
            .order_by(calendar_meetings.c.starts_at)
        )
        return await self._all(statement)

    async def upcoming(self, account_id: str, now: datetime) -> list[CalendarMeeting]:
        statement = (
            select(calendar_meetings)
            .where(calendar_meetings.c.account_id == account_id, calendar_meetings.c.ends_at > now)
            .order_by(calendar_meetings.c.starts_at)
        )
        return await self._all(statement)

    async def record(
        self, meeting: CalendarMeeting, *, meeting_id: str | None, outcome: str, at: datetime
    ) -> None:
        statement = (
            update(calendar_meetings)
            .where(
                calendar_meetings.c.account_id == meeting.account_id,
                calendar_meetings.c.event_id == meeting.event_id,
            )
            .values(meeting_id=meeting_id, outcome=outcome, updated_at=at)
        )
        with database_reachable():
            async with self._engine.begin() as connection:
                await connection.execute(statement)

    async def set_skipped(
        self, account_id: str, event_id: str, *, skipped: bool, at: datetime
    ) -> CalendarMeeting:
        statement = (
            update(calendar_meetings)
            .where(
                and_(
                    calendar_meetings.c.account_id == account_id,
                    calendar_meetings.c.event_id == event_id,
                    calendar_meetings.c.meeting_id.is_(None),
                )
            )
            .values(skipped=skipped, updated_at=at)
            .returning(calendar_meetings)
        )
        with database_reachable():
            async with self._engine.begin() as connection:
                row = (await connection.execute(statement)).mappings().first()
        if row is None:
            raise FakeYouError(ErrorCode.CALENDAR_MEETING_UNKNOWN, event_id=event_id)
        return _meeting(row)

    @asynccontextmanager
    async def leading(self) -> AsyncGenerator[bool]:
        with database_reachable():
            async with self._engine.connect() as connection:
                won: bool | None = (
                    await connection.execute(select(func.pg_try_advisory_lock(SCHEDULER_LOCK)))
                ).scalar_one()
                try:
                    yield bool(won)
                finally:
                    if won:
                        await connection.execute(select(func.pg_advisory_unlock(SCHEDULER_LOCK)))

    async def _all(self, statement: Select[Any]) -> list[CalendarMeeting]:
        with database_reachable():
            async with self._engine.connect() as connection:
                rows = (await connection.execute(statement)).mappings().all()
        return [_meeting(row) for row in rows]


def create_calendar_meetings(settings: Settings) -> CalendarMeetingStore:
    database = settings.database
    return CalendarMeetingStore(
        create_async_engine_for_url(
            require_url(configured_url(settings)),
            connect_timeout_seconds=database.connect_timeout_seconds,
            statement_timeout_seconds=database.statement_timeout_seconds,
        )
    )

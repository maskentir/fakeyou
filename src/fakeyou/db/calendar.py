from collections.abc import AsyncGenerator, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import (
    ColumnElement,
    Select,
    Update,
    and_,
    case,
    delete,
    exists,
    func,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import Insert, insert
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
from fakeyou.db.tables import calendar_meetings, meeting_sessions
from fakeyou.foundation.taxonomy import TERMINAL_PHASES

SCHEDULER_LOCK = 0x43414C454E444152


@dataclass(frozen=True, slots=True)
class CalendarEvent:
    event_id: str
    title: str
    meet_link: str
    starts_at: datetime
    ends_at: datetime
    attended: bool = True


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
    settled_at: datetime | None = None
    attended: bool = True


@dataclass(frozen=True, slots=True)
class SyncWindow:
    starts: datetime
    ends: datetime
    at: datetime


@dataclass(frozen=True, slots=True)
class DueWindow:
    now: datetime
    lead: timedelta
    late: timedelta


class CalendarMeetingRepository(Protocol):
    async def sync(
        self, account_id: str, events: Sequence[CalendarEvent], window: SyncWindow
    ) -> None: ...

    async def due(self, window: DueWindow) -> list[CalendarMeeting]: ...

    async def upcoming(self, account_id: str, now: datetime) -> list[CalendarMeeting]: ...

    async def claim(self, meeting: CalendarMeeting, meeting_id: str, at: datetime) -> bool: ...

    async def record_outcome(
        self, meeting: CalendarMeeting, outcome: str, at: datetime
    ) -> None: ...

    async def settle(
        self, meeting: CalendarMeeting, meeting_id: str, outcome: str, at: datetime
    ) -> None: ...

    async def release(self, meeting: CalendarMeeting, meeting_id: str, at: datetime) -> None: ...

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
        settled_at=row["settled_at"],
        attended=row["attended"],
    )


def _row(meeting: CalendarMeeting) -> ColumnElement[bool]:
    return and_(
        calendar_meetings.c.account_id == meeting.account_id,
        calendar_meetings.c.event_id == meeting.event_id,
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
        table = calendar_meetings
        stale = delete(table).where(
            table.c.account_id == account_id,
            table.c.starts_at >= window.starts,
            table.c.starts_at < window.ends,
            table.c.event_id.not_in([event.event_id for event in events]),
            table.c.settled_at.is_(None),
            ~table.c.skipped,
        )
        with database_reachable():
            async with self._engine.begin() as connection:
                await connection.execute(stale)
                for event in events:
                    await connection.execute(_upsert(account_id, event, window.at))

    async def due(self, window: DueWindow) -> list[CalendarMeeting]:
        table = calendar_meetings
        statement = (
            select(table)
            .where(
                table.c.starts_at <= window.now + window.lead,
                table.c.starts_at >= window.now - window.late,
                table.c.ends_at > window.now,
                table.c.settled_at.is_(None),
                ~table.c.skipped,
                table.c.attended,
            )
            .order_by(table.c.starts_at)
        )
        return await self._all(statement)

    async def upcoming(self, account_id: str, now: datetime) -> list[CalendarMeeting]:
        statement = (
            select(calendar_meetings)
            .where(calendar_meetings.c.account_id == account_id, calendar_meetings.c.ends_at > now)
            .order_by(calendar_meetings.c.starts_at)
        )
        return await self._all(statement)

    async def claim(self, meeting: CalendarMeeting, meeting_id: str, at: datetime) -> bool:
        table = calendar_meetings
        statement = (
            update(table)
            .where(
                _row(meeting),
                or_(table.c.meeting_id.is_(None), table.c.meeting_id == meeting_id),
                table.c.settled_at.is_(None),
                ~table.c.skipped,
                table.c.attended,
            )
            .values(meeting_id=meeting_id, updated_at=at)
            .returning(table.c.event_id)
        )
        with database_reachable():
            async with self._engine.begin() as connection:
                claimed = (await connection.execute(statement)).first()
        return claimed is not None

    async def record_outcome(self, meeting: CalendarMeeting, outcome: str, at: datetime) -> None:
        statement = (
            update(calendar_meetings)
            .where(_row(meeting), calendar_meetings.c.settled_at.is_(None))
            .values(outcome=outcome, updated_at=at)
        )
        await self._execute(statement)

    async def settle(
        self, meeting: CalendarMeeting, meeting_id: str, outcome: str, at: datetime
    ) -> None:
        statement = (
            update(calendar_meetings)
            .where(_row(meeting), calendar_meetings.c.meeting_id == meeting_id)
            .values(outcome=outcome, settled_at=at, updated_at=at)
        )
        await self._execute(statement)

    async def release(self, meeting: CalendarMeeting, meeting_id: str, at: datetime) -> None:
        statement = (
            update(calendar_meetings)
            .where(
                _row(meeting),
                calendar_meetings.c.meeting_id == meeting_id,
                calendar_meetings.c.settled_at.is_(None),
            )
            .values(meeting_id=None, updated_at=at)
        )
        await self._execute(statement)

    async def set_skipped(
        self, account_id: str, event_id: str, *, skipped: bool, at: datetime
    ) -> CalendarMeeting:
        statement = (
            update(calendar_meetings)
            .where(
                calendar_meetings.c.account_id == account_id,
                calendar_meetings.c.event_id == event_id,
                calendar_meetings.c.meeting_id.is_(None),
            )
            .values(
                skipped=skipped,
                updated_at=at,
                **({} if skipped else {"attended": True}),
            )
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
                await connection.commit()
                try:
                    yield bool(won)
                finally:
                    if won:
                        await connection.execute(select(func.pg_advisory_unlock(SCHEDULER_LOCK)))
                        await connection.commit()

    async def _execute(self, statement: Update) -> None:
        with database_reachable():
            async with self._engine.begin() as connection:
                await connection.execute(statement)

    async def _all(self, statement: Select[Any]) -> list[CalendarMeeting]:
        with database_reachable():
            async with self._engine.connect() as connection:
                rows = (await connection.execute(statement)).mappings().all()
        return [_meeting(row) for row in rows]


def _upsert(account_id: str, event: CalendarEvent, at: datetime) -> Insert:
    table = calendar_meetings
    values = {
        "title": event.title,
        "meet_link": event.meet_link,
        "starts_at": event.starts_at,
        "ends_at": event.ends_at,
        "attended": event.attended,
        "updated_at": at,
    }
    statement = insert(table).values(account_id=account_id, event_id=event.event_id, **values)
    in_progress = exists().where(
        meeting_sessions.c.meeting_id == table.c.meeting_id,
        meeting_sessions.c.phase.not_in(sorted(TERMINAL_PHASES)),
    )
    moved = and_(table.c.starts_at != statement.excluded.starts_at, ~in_progress)

    def reset(column: str) -> ColumnElement[Any]:
        return case((moved, None), else_=table.c[column])

    return statement.on_conflict_do_update(
        index_elements=["account_id", "event_id"],
        set_={
            **values,
            "meeting_id": reset("meeting_id"),
            "outcome": reset("outcome"),
            "settled_at": reset("settled_at"),
        },
    )


def create_calendar_meetings(settings: Settings) -> CalendarMeetingStore:
    database = settings.database
    return CalendarMeetingStore(
        create_async_engine_for_url(
            require_url(configured_url(settings)),
            connect_timeout_seconds=database.connect_timeout_seconds,
            statement_timeout_seconds=database.statement_timeout_seconds,
        )
    )

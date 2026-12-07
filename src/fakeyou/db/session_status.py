from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal, Protocol, cast

from sqlalchemy import (
    ColumnElement,
    Executable,
    Select,
    and_,
    case,
    delete,
    func,
    literal,
    or_,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import RowMapping
from sqlalchemy.exc import DisconnectionError, OperationalError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import Settings
from fakeyou.db.engine import configured_url, create_async_engine_for_url, require_url
from fakeyou.db.schema import require_current_on
from fakeyou.db.tables import meeting_sessions, owner_lock, twins
from fakeyou.foundation.taxonomy import TERMINAL_PHASES, PublicPhase, TerminalReason

DesiredState = Literal["created", "joined", "stopped"]


@dataclass(frozen=True, slots=True)
class SessionStatus:
    meeting_id: str
    owner_id: str
    desired_state: DesiredState
    phase: PublicPhase
    terminal_reason: TerminalReason | None
    detail: str | None
    attempt_id: str | None
    created_at: datetime
    updated_at: datetime
    attempts: int = 0
    lease_owner: str | None = None
    join_requested_at: datetime | None = None
    admitted_at: datetime | None = None
    live_seconds_cap: float | None = None

    @property
    def terminal(self) -> bool:
        return self.phase in TERMINAL_PHASES


@dataclass(frozen=True, slots=True)
class JoinRecord:
    meeting_id: str
    join_requested_at: datetime
    admitted_at: datetime | None
    phase: PublicPhase
    terminal_reason: TerminalReason | None
    scheduled_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class LiveWindow:
    since: datetime
    now: datetime
    default_duration: float


@dataclass(frozen=True, slots=True)
class JoinLimits:
    live_meetings: int
    live_seconds: float
    window: LiveWindow


@dataclass(frozen=True, slots=True)
class PhaseUpdate:
    phase: PublicPhase
    at: datetime
    terminal_reason: TerminalReason | None = None
    detail: str | None = None


class SessionStatusRepository(Protocol):
    async def create(
        self,
        meeting_id: str,
        owner_id: str,
        at: datetime,
        *,
        payload: Mapping[str, Any] | None = None,
    ) -> SessionStatus | None: ...

    async def get(self, meeting_id: str) -> SessionStatus | None: ...

    async def payload(self, meeting_id: str) -> dict[str, Any] | None: ...

    async def payloads_for(self, owner_id: str) -> list[dict[str, Any]]: ...

    async def list_for(self, owner_id: str) -> list[SessionStatus]: ...

    async def desire(
        self, meeting_id: str, state: DesiredState, at: datetime
    ) -> SessionStatus | None: ...

    async def join_within(
        self, meeting_id: str, owner_id: str, limits: JoinLimits | None, at: datetime
    ) -> SessionStatus | None: ...

    async def record_phase(
        self, meeting_id: str, change: PhaseUpdate, *, attempt_id: str | None = None
    ) -> SessionStatus | None: ...

    async def discard(self, meeting_id: str) -> None: ...

    async def join_records(self, owner_id: str, since: datetime) -> list[JoinRecord]: ...

    async def committed_seconds(
        self, owner_id: str, window: LiveWindow, *, excluding: str | None = None
    ) -> float: ...

    async def schedule(self, meeting_id: str, scheduled_at: datetime) -> None: ...

    async def claim(
        self,
        worker_id: str,
        attempt_id: str,
        lease_seconds: float,
        *,
        meeting_id: str | None = None,
    ) -> SessionStatus | None: ...

    async def claimable(self) -> list[SessionStatus]: ...

    async def renew(
        self, meeting_id: str, worker_id: str, attempt_id: str, lease_seconds: float
    ) -> SessionStatus | None: ...

    async def release(self, meeting_id: str, worker_id: str, attempt_id: str) -> None: ...


def _status(row: RowMapping) -> SessionStatus:
    return SessionStatus(
        meeting_id=row["meeting_id"],
        owner_id=row["owner_id"],
        desired_state=cast(DesiredState, row["desired_state"]),
        phase=cast(PublicPhase, row["phase"]),
        terminal_reason=cast(TerminalReason | None, row["terminal_reason"]),
        detail=row["detail"],
        attempt_id=row["attempt_id"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
        attempts=row["attempts"],
        lease_owner=row["lease_owner"],
        join_requested_at=row["join_requested_at"],
        admitted_at=row["admitted_at"],
        live_seconds_cap=row["live_seconds_cap"],
    )


ADMITTED_PHASES: frozenset[PublicPhase] = frozenset({"admitted", "active"})
SECONDS_PER_MINUTE = 60


def _epoch(moment: ColumnElement[Any] | datetime) -> ColumnElement[Any]:
    return func.extract("epoch", literal(moment) if isinstance(moment, datetime) else moment)


def _committed(owner_id: str, window: LiveWindow, excluding: str | None) -> Select[Any]:
    sessions = meeting_sessions
    terminal = sessions.c.phase.in_(sorted(TERMINAL_PHASES))
    duration = func.coalesce(
        sessions.c.live_seconds_cap,
        sessions.c.payload["duration"].as_float(),
        window.default_duration,
    )
    admitted = _epoch(sessions.c.admitted_at)
    counted_from = func.greatest(admitted, _epoch(window.since))
    allowed_until = admitted + duration
    spent = case(
        (
            terminal & sessions.c.admitted_at.is_not(None),
            func.greatest(
                func.least(_epoch(sessions.c.updated_at), allowed_until) - counted_from, 0
            ),
        ),
        (
            ~terminal & sessions.c.admitted_at.is_not(None),
            func.greatest(allowed_until - counted_from, 0),
        ),
        (~terminal & sessions.c.join_requested_at.is_not(None), duration),
        else_=0,
    )
    statement = select(func.coalesce(func.sum(spent), 0)).where(sessions.c.owner_id == owner_id)
    if excluding is not None:
        statement = statement.where(sessions.c.meeting_id != excluding)
    return statement


def _join_request(state: DesiredState, at: datetime) -> dict[str, object]:
    if state != "joined":
        return {}
    return {"join_requested_at": func.coalesce(meeting_sessions.c.join_requested_at, at)}


def _admission(change: PhaseUpdate) -> dict[str, object]:
    if change.phase not in ADMITTED_PHASES:
        return {}
    return {"admitted_at": func.coalesce(meeting_sessions.c.admitted_at, change.at)}


@contextmanager
def _reachable() -> Iterator[None]:
    try:
        yield
    except (OperationalError, DisconnectionError) as error:
        raise FakeYouError(ErrorCode.DATABASE_UNREACHABLE) from error


class SessionStatusStore:
    def __init__(self, engine: AsyncEngine) -> None:
        self._engine = engine
        self._schema_current = False

    async def close(self) -> None:
        await self._engine.dispose()

    async def require_current(self) -> None:
        if self._schema_current:
            return
        with _reachable():
            async with self._engine.connect() as connection:
                await connection.run_sync(require_current_on)
        self._schema_current = True

    async def create(
        self,
        meeting_id: str,
        owner_id: str,
        at: datetime,
        *,
        payload: Mapping[str, Any] | None = None,
    ) -> SessionStatus | None:
        return await self._first(
            insert(meeting_sessions)
            .values(
                meeting_id=meeting_id,
                owner_id=owner_id,
                desired_state="created",
                phase="created",
                created_at=at,
                updated_at=at,
                payload=dict(payload) if payload is not None else None,
            )
            .on_conflict_do_nothing(index_elements=[meeting_sessions.c.meeting_id])
            .returning(meeting_sessions)
        )

    async def payload(self, meeting_id: str) -> dict[str, Any] | None:
        statement = select(meeting_sessions.c.payload).where(
            meeting_sessions.c.meeting_id == meeting_id
        )
        with _reachable():
            async with self._engine.connect() as connection:
                row = (await connection.execute(statement)).first()
        if row is None or row[0] is None:
            return None
        return dict(row[0])

    async def payloads_for(self, owner_id: str) -> list[dict[str, Any]]:
        statement = (
            select(meeting_sessions.c.payload)
            .where(
                meeting_sessions.c.owner_id == owner_id,
                meeting_sessions.c.payload.is_not(None),
            )
            .order_by(meeting_sessions.c.created_at, meeting_sessions.c.meeting_id)
        )
        with _reachable():
            async with self._engine.connect() as connection:
                rows = (await connection.execute(statement)).all()
        return [dict(row[0]) for row in rows]

    async def get(self, meeting_id: str) -> SessionStatus | None:
        return await self._first(
            select(meeting_sessions).where(meeting_sessions.c.meeting_id == meeting_id)
        )

    async def list_for(self, owner_id: str) -> list[SessionStatus]:
        statement = (
            select(meeting_sessions)
            .where(meeting_sessions.c.owner_id == owner_id)
            .order_by(meeting_sessions.c.created_at, meeting_sessions.c.meeting_id)
        )
        with _reachable():
            async with self._engine.connect() as connection:
                rows = (await connection.execute(statement)).mappings().all()
        return [_status(row) for row in rows]

    async def desire(
        self, meeting_id: str, state: DesiredState, at: datetime
    ) -> SessionStatus | None:
        return await self._first(
            update(meeting_sessions)
            .where(
                meeting_sessions.c.meeting_id == meeting_id,
                meeting_sessions.c.desired_state != state,
                meeting_sessions.c.phase.not_in(sorted(TERMINAL_PHASES)),
            )
            .values(desired_state=state, updated_at=at, **_join_request(state, at))
            .returning(meeting_sessions)
        )

    async def join_within(
        self, meeting_id: str, owner_id: str, limits: JoinLimits | None, at: datetime
    ) -> SessionStatus | None:
        joinable = and_(
            meeting_sessions.c.meeting_id == meeting_id,
            meeting_sessions.c.desired_state != "joined",
            meeting_sessions.c.phase.not_in(sorted(TERMINAL_PHASES)),
        )
        with _reachable():
            async with self._engine.begin() as connection:
                await connection.execute(owner_lock(owner_id))
                current = (
                    (await connection.execute(select(meeting_sessions).where(joinable)))
                    .mappings()
                    .first()
                )
                if current is None:
                    return None
                await _refuse_retired_twin(connection, (current["payload"] or {}).get("twin_id"))
                reserved = {}
                if limits is not None:
                    reserved["live_seconds_cap"] = await _reserve(connection, current, limits)
                statement = (
                    update(meeting_sessions)
                    .where(joinable)
                    .values(
                        desired_state="joined",
                        updated_at=at,
                        **reserved,
                        **_join_request("joined", at),
                    )
                    .returning(meeting_sessions)
                )
                row = (await connection.execute(statement)).mappings().first()
        return _status(row) if row is not None else None

    async def join_records(self, owner_id: str, since: datetime) -> list[JoinRecord]:
        sessions = meeting_sessions
        statement = (
            select(sessions)
            .where(sessions.c.owner_id == owner_id, sessions.c.join_requested_at >= since)
            .order_by(sessions.c.join_requested_at)
        )
        with _reachable():
            async with self._engine.connect() as connection:
                rows = (await connection.execute(statement)).mappings().all()
        return [
            JoinRecord(
                meeting_id=row["meeting_id"],
                join_requested_at=row["join_requested_at"],
                admitted_at=row["admitted_at"],
                phase=cast(PublicPhase, row["phase"]),
                terminal_reason=cast(TerminalReason | None, row["terminal_reason"]),
                scheduled_at=row["scheduled_at"],
            )
            for row in rows
        ]

    async def committed_seconds(
        self, owner_id: str, window: LiveWindow, *, excluding: str | None = None
    ) -> float:
        with _reachable():
            async with self._engine.connect() as connection:
                total = (
                    await connection.execute(_committed(owner_id, window, excluding))
                ).scalar_one()
        return float(total)

    async def schedule(self, meeting_id: str, scheduled_at: datetime) -> None:
        statement = (
            update(meeting_sessions)
            .where(meeting_sessions.c.meeting_id == meeting_id)
            .values(scheduled_at=func.coalesce(meeting_sessions.c.scheduled_at, scheduled_at))
        )
        with _reachable():
            async with self._engine.begin() as connection:
                await connection.execute(statement)

    async def record_phase(
        self, meeting_id: str, change: PhaseUpdate, *, attempt_id: str | None = None
    ) -> SessionStatus | None:
        fenced = [] if attempt_id is None else [meeting_sessions.c.attempt_id == attempt_id]
        return await self._first(
            update(meeting_sessions)
            .where(
                meeting_sessions.c.meeting_id == meeting_id,
                meeting_sessions.c.phase.not_in(sorted(TERMINAL_PHASES)),
                *fenced,
            )
            .values(
                phase=change.phase,
                terminal_reason=change.terminal_reason,
                detail=change.detail,
                updated_at=change.at,
                **({"attempts": 0} if change.phase == "active" else {}),
                **_admission(change),
            )
            .returning(meeting_sessions)
        )

    async def claim(
        self,
        worker_id: str,
        attempt_id: str,
        lease_seconds: float,
        *,
        meeting_id: str | None = None,
    ) -> SessionStatus | None:
        wanted = [
            meeting_sessions.c.desired_state.in_(("joined", "stopped")),
            meeting_sessions.c.phase.not_in(sorted(TERMINAL_PHASES)),
            or_(
                meeting_sessions.c.lease_expires_at.is_(None),
                meeting_sessions.c.lease_expires_at < func.now(),
            ),
        ]
        if meeting_id is not None:
            wanted.append(meeting_sessions.c.meeting_id == meeting_id)
        free = (
            select(meeting_sessions.c.meeting_id)
            .where(*wanted)
            .order_by(meeting_sessions.c.updated_at, meeting_sessions.c.meeting_id)
            .limit(1)
            .with_for_update(skip_locked=True)
            .scalar_subquery()
        )
        return await self._first(
            update(meeting_sessions)
            .where(meeting_sessions.c.meeting_id == free)
            .values(
                lease_owner=worker_id,
                lease_expires_at=func.now() + timedelta(seconds=lease_seconds),
                attempt_id=attempt_id,
                attempts=meeting_sessions.c.attempts + 1,
            )
            .returning(meeting_sessions)
        )

    async def claimable(self) -> list[SessionStatus]:
        statement = (
            select(meeting_sessions)
            .where(
                meeting_sessions.c.desired_state.in_(("joined", "stopped")),
                meeting_sessions.c.phase.not_in(sorted(TERMINAL_PHASES)),
                or_(
                    meeting_sessions.c.lease_expires_at.is_(None),
                    meeting_sessions.c.lease_expires_at < func.now(),
                ),
            )
            .order_by(meeting_sessions.c.updated_at, meeting_sessions.c.meeting_id)
        )
        with _reachable():
            async with self._engine.connect() as connection:
                rows = (await connection.execute(statement)).mappings().all()
        return [_status(row) for row in rows]

    async def renew(
        self, meeting_id: str, worker_id: str, attempt_id: str, lease_seconds: float
    ) -> SessionStatus | None:
        return await self._first(
            update(meeting_sessions)
            .where(*self._held(meeting_id, worker_id, attempt_id))
            .values(lease_expires_at=func.now() + timedelta(seconds=lease_seconds))
            .returning(meeting_sessions)
        )

    async def release(self, meeting_id: str, worker_id: str, attempt_id: str) -> None:
        await self._first(
            update(meeting_sessions)
            .where(*self._held(meeting_id, worker_id, attempt_id))
            .values(lease_owner=None, lease_expires_at=None)
            .returning(meeting_sessions)
        )

    @staticmethod
    def _held(meeting_id: str, worker_id: str, attempt_id: str) -> tuple[ColumnElement[bool], ...]:
        return (
            meeting_sessions.c.meeting_id == meeting_id,
            meeting_sessions.c.lease_owner == worker_id,
            meeting_sessions.c.attempt_id == attempt_id,
        )

    async def discard(self, meeting_id: str) -> None:
        with _reachable():
            async with self._engine.begin() as connection:
                await connection.execute(
                    delete(meeting_sessions).where(meeting_sessions.c.meeting_id == meeting_id)
                )

    async def _first(self, statement: Executable) -> SessionStatus | None:
        with _reachable():
            async with self._engine.begin() as connection:
                row = (await connection.execute(statement)).mappings().first()
        return None if row is None else _status(row)


async def _refuse_retired_twin(connection: AsyncConnection, twin_id: object) -> None:
    retired = select(twins.c.twin_id).where(
        twins.c.twin_id == twin_id, twins.c.retired_at.is_not(None)
    )
    if (await connection.execute(retired)).first() is not None:
        raise FakeYouError(ErrorCode.TWIN_UNKNOWN, twin_id=twin_id)


async def _reserve(connection: AsyncConnection, current: RowMapping, limits: JoinLimits) -> float:
    owner_id, meeting_id = current["owner_id"], current["meeting_id"]
    other = meeting_sessions.alias("other")
    live = (
        select(func.count())
        .select_from(other)
        .where(
            other.c.owner_id == owner_id,
            other.c.meeting_id != meeting_id,
            other.c.phase.not_in(sorted(TERMINAL_PHASES)),
            or_(
                other.c.desired_state == "joined",
                and_(other.c.desired_state == "stopped", other.c.phase != "created"),
            ),
        )
    )
    if (await connection.execute(live)).scalar_one() >= limits.live_meetings:
        raise FakeYouError(
            ErrorCode.ACCOUNT_LIMIT_REACHED,
            limit=f"{limits.live_meetings} live meetings at once",
        )
    committed = (
        await connection.execute(_committed(owner_id, limits.window, meeting_id))
    ).scalar_one()
    remaining = limits.live_seconds - float(committed)
    if remaining < SECONDS_PER_MINUTE:
        raise FakeYouError(
            ErrorCode.ACCOUNT_LIMIT_REACHED,
            limit=f"{limits.live_seconds / SECONDS_PER_MINUTE:g} live minutes per day",
        )
    wanted = (current["payload"] or {}).get("duration")
    return min(float(wanted or limits.window.default_duration), remaining)


def create_session_status(settings: Settings) -> SessionStatusStore:
    database = settings.database
    url = require_url(configured_url(settings))
    return SessionStatusStore(
        create_async_engine_for_url(
            url,
            connect_timeout_seconds=database.connect_timeout_seconds,
            statement_timeout_seconds=database.statement_timeout_seconds,
        )
    )

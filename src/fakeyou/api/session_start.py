from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import Protocol
from uuid import uuid4

from fakeyou.api.limits import Allowance
from fakeyou.api.schemas import SessionCreate, SessionSnapshot, build_snapshot
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import parse_session_id
from fakeyou.db.owner_model import OwnerModelSnapshot, TwinScope
from fakeyou.db.session_status import (
    SECONDS_PER_MINUTE,
    JoinLimits,
    LiveWindow,
    SessionStatus,
    SessionStatusRepository,
)
from fakeyou.persistence.owner_model import FrozenOwnerModel


class OwnerModelSnapshots(Protocol):
    async def snapshot(self, scope: TwinScope) -> OwnerModelSnapshot: ...


def refuse_existing(status: SessionStatus | None, meeting_id: str) -> FakeYouError:
    if status is not None and status.terminal:
        return FakeYouError(ErrorCode.MEETING_ALREADY_ENDED, meeting_id=meeting_id)
    return FakeYouError(ErrorCode.MEETING_UNFINISHED_SESSION, meeting_id=meeting_id)


def verify_identity(create: SessionCreate, owner_id: str) -> None:
    if create.owner_id != owner_id:
        raise FakeYouError(ErrorCode.PERSONA_IDENTITY_MISMATCH)
    if create.persona is not None and (
        create.persona.owner_id != create.owner_id or create.persona.twin_id != create.twin_id
    ):
        raise FakeYouError(ErrorCode.PERSONA_IDENTITY_MISMATCH)
    if create.brief is not None and (
        create.brief.owner_id != create.owner_id or create.brief.twin_id != create.twin_id
    ):
        raise FakeYouError(ErrorCode.MEETING_BRIEF_SCOPE_MISMATCH)


async def check_request(allowance: Allowance, payload: SessionCreate, longest: float) -> None:
    owner = allowance.owner
    verify_identity(payload, owner.principal.owner_id)
    await owner.require_twin(payload.twin_id)
    if payload.duration is not None:
        allowance.require_within(payload.duration, longest, "seconds per meeting")


def live_window(now: datetime, default_duration: float) -> LiveWindow:
    day = datetime.combine(now.astimezone(UTC).date(), time(), UTC)
    return LiveWindow(since=day, now=now, default_duration=default_duration)


async def join_within_limits(
    allowance: Allowance, repository: SessionStatusRepository, meeting_id: str, window: LiveWindow
) -> SessionStatus:
    principal = allowance.principal
    if principal.is_admin:
        joined = await repository.desire(meeting_id, "joined", window.now)
    else:
        limits = JoinLimits(
            live_meetings=allowance.limits.live_meetings_per_account,
            live_seconds=allowance.limits.live_minutes_per_day * SECONDS_PER_MINUTE,
            window=window,
        )
        joined = await repository.join_within(meeting_id, principal.owner_id, limits, window.now)
    if joined is None:
        raise refuse_existing(await repository.get(meeting_id), meeting_id)
    return joined


@dataclass(frozen=True, slots=True)
class StartStamp:
    at: str
    created: datetime
    trace_id: str
    keys_supplied: bool = False


@dataclass(frozen=True, slots=True)
class SessionStarter:
    allowance: Allowance
    repository: SessionStatusRepository
    owner_models: OwnerModelSnapshots
    longest_seconds: float

    async def _require_live_minutes(self, now: datetime) -> None:
        principal = self.allowance.principal
        if principal.is_admin:
            return
        minutes = self.allowance.limits.live_minutes_per_day
        window = live_window(now, self.longest_seconds)
        committed = await self.repository.committed_seconds(principal.owner_id, window)
        if minutes * SECONDS_PER_MINUTE - committed < SECONDS_PER_MINUTE:
            raise FakeYouError(
                ErrorCode.ACCOUNT_LIMIT_REACHED, limit=f"{minutes} live minutes per day"
            )

    async def start(
        self, payload: SessionCreate, stamp: StartStamp
    ) -> tuple[SessionSnapshot, SessionStatus]:
        owner_id = self.allowance.principal.owner_id
        await check_request(self.allowance, payload, self.longest_seconds)
        await self._require_live_minutes(stamp.created)
        meeting_id = (
            uuid4().hex
            if payload.meeting_id is None
            else parse_session_id(payload.meeting_id, field="meeting_id")
        )
        frozen = await self.owner_models.snapshot(TwinScope(owner_id, payload.twin_id))
        snapshot = build_snapshot(
            payload,
            meeting_id=meeting_id,
            at=stamp.at,
            keys_supplied=stamp.keys_supplied,
            owner_model=FrozenOwnerModel.of(frozen),
        ).with_trace_id(stamp.trace_id)
        status = await self.repository.create(
            meeting_id, owner_id, stamp.created, payload=snapshot.model_dump(mode="json")
        )
        if status is None:
            existing = await self.repository.get(meeting_id)
            visible = existing if existing is not None and existing.owner_id == owner_id else None
            raise refuse_existing(visible, meeting_id)
        try:
            await self.allowance.spend("meeting")
        except FakeYouError:
            await self.repository.discard(meeting_id)
            raise
        return snapshot, status

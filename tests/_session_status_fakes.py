from collections.abc import Mapping
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Any

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.db.owner_model import OwnerModelSnapshot, TwinScope
from fakeyou.db.session_status import (
    ADMITTED_PHASES,
    SECONDS_PER_MINUTE,
    DesiredState,
    JoinLimits,
    JoinRecord,
    LiveWindow,
    PhaseUpdate,
    SessionStatus,
)
from fakeyou.foundation.taxonomy import TERMINAL_PHASES


class MemoryOwnerModel:
    def __init__(self, current: OwnerModelSnapshot | None = None) -> None:
        self.current = current or OwnerModelSnapshot(version=0, items=())
        self.scopes: list[TwinScope] = []

    async def snapshot(self, scope: TwinScope) -> OwnerModelSnapshot:
        self.scopes.append(scope)
        return self.current


class MemorySessionStatus:
    def __init__(self) -> None:
        self.rows: dict[str, SessionStatus] = {}
        self.payloads: dict[str, dict[str, Any]] = {}
        self.leases: dict[str, str] = {}
        self.expired: set[str] = set()
        self.scheduled: dict[str, datetime] = {}
        self.renewals = 0
        self.retired_twins: set[str] = set()

    def stop_retired_twin(self, owner_id: str, twin_id: str, at: datetime) -> None:
        self.retired_twins.add(twin_id)
        for meeting_id, status in list(self.rows.items()):
            running = not status.terminal and status.desired_state != "stopped"
            twin = (self.payloads.get(meeting_id) or {}).get("twin_id")
            if status.owner_id == owner_id and twin == twin_id and running:
                self.rows[meeting_id] = replace(status, desired_state="stopped", updated_at=at)

    async def create(
        self,
        meeting_id: str,
        owner_id: str,
        at: datetime,
        *,
        payload: Mapping[str, Any] | None = None,
    ) -> SessionStatus | None:
        if meeting_id in self.rows:
            return None
        status = SessionStatus(
            meeting_id=meeting_id,
            owner_id=owner_id,
            desired_state="created",
            phase="created",
            terminal_reason=None,
            detail=None,
            attempt_id=None,
            created_at=at,
            updated_at=at,
        )
        self.rows[meeting_id] = status
        if payload is not None:
            self.payloads[meeting_id] = dict(payload)
        return status

    def seed(self, payload: Mapping[str, Any], at: datetime) -> None:
        meeting_id = str(payload["meeting_id"])
        self.rows[meeting_id] = SessionStatus(
            meeting_id=meeting_id,
            owner_id=str(payload["owner_id"]),
            desired_state="created",
            phase="created",
            terminal_reason=None,
            detail=None,
            attempt_id=None,
            created_at=at,
            updated_at=at,
        )
        self.payloads[meeting_id] = dict(payload)

    async def payload(self, meeting_id: str) -> dict[str, Any] | None:
        stored = self.payloads.get(meeting_id)
        return dict(stored) if stored is not None else None

    async def payloads_for(self, owner_id: str) -> list[dict[str, Any]]:
        owned = [
            self.payloads[status.meeting_id]
            for status in await self.list_for(owner_id)
            if status.meeting_id in self.payloads
        ]
        return [dict(payload) for payload in owned]

    async def get(self, meeting_id: str) -> SessionStatus | None:
        return self.rows.get(meeting_id)

    async def list_for(self, owner_id: str) -> list[SessionStatus]:
        owned = [status for status in self.rows.values() if status.owner_id == owner_id]
        return sorted(owned, key=lambda status: (status.created_at, status.meeting_id))

    async def desire(
        self, meeting_id: str, state: DesiredState, at: datetime
    ) -> SessionStatus | None:
        current = self.rows.get(meeting_id)
        if current is None or current.desired_state == state or current.phase in TERMINAL_PHASES:
            return None
        requested = current.join_requested_at
        if state == "joined" and requested is None:
            requested = at
        updated = replace(current, desired_state=state, updated_at=at, join_requested_at=requested)
        self.rows[meeting_id] = updated
        return updated

    async def join_within(
        self, meeting_id: str, owner_id: str, limits: JoinLimits | None, at: datetime
    ) -> SessionStatus | None:
        live = [
            other
            for other in self.rows.values()
            if other.owner_id == owner_id
            and other.meeting_id != meeting_id
            and other.phase not in TERMINAL_PHASES
            and (
                other.desired_state == "joined"
                or (other.desired_state == "stopped" and other.phase != "created")
            )
        ]
        current = self.rows.get(meeting_id)
        if current is None or current.desired_state == "joined" or current.terminal:
            return None
        payload = self.payloads.get(meeting_id) or {}
        if payload.get("twin_id") in self.retired_twins:
            raise FakeYouError(ErrorCode.TWIN_UNKNOWN, twin_id=payload["twin_id"])
        if limits is None:
            return await self.desire(meeting_id, "joined", at)
        if len(live) >= limits.live_meetings:
            raise FakeYouError(
                ErrorCode.ACCOUNT_LIMIT_REACHED,
                limit=f"{limits.live_meetings} live meetings at once",
            )
        committed = await self.committed_seconds(owner_id, limits.window, excluding=meeting_id)
        remaining = limits.live_seconds - committed
        if remaining < SECONDS_PER_MINUTE:
            raise FakeYouError(
                ErrorCode.ACCOUNT_LIMIT_REACHED,
                limit=f"{limits.live_seconds / SECONDS_PER_MINUTE:g} live minutes per day",
            )
        wanted = payload.get("duration")
        cap = min(float(wanted or limits.window.default_duration), remaining)
        self.rows[meeting_id] = replace(current, live_seconds_cap=cap)
        return await self.desire(meeting_id, "joined", at)

    async def record_phase(
        self, meeting_id: str, change: PhaseUpdate, *, attempt_id: str | None = None
    ) -> SessionStatus | None:
        current = self.rows.get(meeting_id)
        if current is None or current.phase in TERMINAL_PHASES:
            return None
        if attempt_id is not None and current.attempt_id != attempt_id:
            return None
        updated = replace(
            current,
            phase=change.phase,
            terminal_reason=change.terminal_reason,
            detail=change.detail,
            updated_at=change.at,
            attempts=0 if change.phase == "active" else current.attempts,
            admitted_at=current.admitted_at
            or (change.at if change.phase in ADMITTED_PHASES else None),
        )
        self.rows[meeting_id] = updated
        return updated

    async def discard(self, meeting_id: str) -> None:
        self.rows.pop(meeting_id, None)
        self.payloads.pop(meeting_id, None)

    async def committed_seconds(
        self, owner_id: str, window: LiveWindow, *, excluding: str | None = None
    ) -> float:
        total = 0.0
        for status in self.rows.values():
            if status.owner_id != owner_id or status.meeting_id == excluding:
                continue
            wanted = (self.payloads.get(status.meeting_id) or {}).get("duration")
            duration = status.live_seconds_cap or float(wanted or window.default_duration)
            if status.admitted_at is not None:
                start = max(status.admitted_at, window.since)
                allowed = status.admitted_at + timedelta(seconds=duration)
                end = min(status.updated_at, allowed) if status.terminal else allowed
                total += max((end - start).total_seconds(), 0.0)
            elif not status.terminal and status.join_requested_at is not None:
                total += duration
        return total

    async def schedule(self, meeting_id: str, scheduled_at: datetime) -> None:
        self.scheduled.setdefault(meeting_id, scheduled_at)

    async def join_records(self, owner_id: str, since: datetime) -> list[JoinRecord]:
        return sorted(
            (
                JoinRecord(
                    meeting_id=status.meeting_id,
                    join_requested_at=status.join_requested_at,
                    admitted_at=status.admitted_at,
                    phase=status.phase,
                    terminal_reason=status.terminal_reason,
                    scheduled_at=self.scheduled.get(status.meeting_id),
                )
                for status in self.rows.values()
                if status.owner_id == owner_id
                and status.join_requested_at is not None
                and status.join_requested_at >= since
            ),
            key=lambda record: record.join_requested_at,
        )

    async def claim(
        self,
        worker_id: str,
        attempt_id: str,
        lease_seconds: float,
        *,
        meeting_id: str | None = None,
    ) -> SessionStatus | None:
        del lease_seconds
        for candidate_id, status in sorted(self.rows.items(), key=lambda item: item[1].updated_at):
            if meeting_id is not None and candidate_id != meeting_id:
                continue
            free = self.leases.get(candidate_id) is None or candidate_id in self.expired
            if status.desired_state in ("joined", "stopped") and not status.terminal and free:
                meeting_id = candidate_id
                self.leases[meeting_id] = worker_id
                self.expired.discard(meeting_id)
                claimed = replace(
                    status,
                    attempt_id=attempt_id,
                    attempts=status.attempts + 1,
                    lease_owner=worker_id,
                )
                self.rows[meeting_id] = claimed
                return claimed
        return None

    async def claimable(self) -> list[SessionStatus]:
        return [
            status
            for meeting_id, status in sorted(
                self.rows.items(), key=lambda item: (item[1].updated_at, item[0])
            )
            if status.desired_state in ("joined", "stopped")
            and not status.terminal
            and (self.leases.get(meeting_id) is None or meeting_id in self.expired)
        ]

    async def renew(
        self, meeting_id: str, worker_id: str, attempt_id: str, lease_seconds: float
    ) -> SessionStatus | None:
        del lease_seconds
        status = self.rows.get(meeting_id)
        if status is None or self.leases.get(meeting_id) != worker_id:
            return None
        if status.attempt_id != attempt_id:
            return None
        self.renewals += 1
        return status

    async def release(self, meeting_id: str, worker_id: str, attempt_id: str) -> None:
        status = self.rows.get(meeting_id)
        if status is not None and status.attempt_id == attempt_id:
            if self.leases.get(meeting_id) == worker_id:
                self.leases.pop(meeting_id)


def generous_limits(live_meetings: int, now: datetime) -> JoinLimits:
    return JoinLimits(
        live_meetings=live_meetings,
        live_seconds=float(24 * 60 * 60),
        window=LiveWindow(since=now - timedelta(days=1), now=now, default_duration=7200.0),
    )

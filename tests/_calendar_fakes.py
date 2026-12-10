from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.db.calendar import CalendarEvent, CalendarMeeting, DueWindow, SyncWindow
from tests._session_status_fakes import MemorySessionStatus


class MemoryCalendarMeetings:
    def __init__(
        self, *, leading: bool = True, sessions: MemorySessionStatus | None = None
    ) -> None:
        self.rows: dict[tuple[str, str], CalendarMeeting] = {}
        self.lead = leading
        self.sessions = sessions

    def _in_progress(self, meeting_id: str | None) -> bool:
        if self.sessions is None or meeting_id is None:
            return False
        status = self.sessions.rows.get(meeting_id)
        return status is not None and not status.terminal

    async def sync(
        self, account_id: str, events: Sequence[CalendarEvent], window: SyncWindow
    ) -> None:
        kept = {event.event_id for event in events}
        for key, meeting in list(self.rows.items()):
            in_window = window.starts <= meeting.starts_at < window.ends
            open_row = meeting.settled_at is None and not meeting.skipped
            if key[0] == account_id and in_window and open_row and key[1] not in kept:
                del self.rows[key]
        for event in events:
            current = self.rows.get((account_id, event.event_id))
            fresh = CalendarMeeting(
                account_id=account_id,
                event_id=event.event_id,
                title=event.title,
                meet_link=event.meet_link,
                starts_at=event.starts_at,
                ends_at=event.ends_at,
                skipped=False,
                meeting_id=None,
                outcome=None,
                updated_at=window.at,
                attended=event.attended,
            )
            unmoved = current is not None and current.starts_at == event.starts_at
            if current is not None and (unmoved or self._in_progress(current.meeting_id)):
                fresh = replace(
                    current,
                    title=event.title,
                    meet_link=event.meet_link,
                    starts_at=event.starts_at,
                    ends_at=event.ends_at,
                    attended=event.attended,
                    updated_at=window.at,
                )
            elif current is not None:
                fresh = replace(fresh, skipped=current.skipped)
            self.rows[(account_id, event.event_id)] = fresh

    async def due(self, window: DueWindow) -> list[CalendarMeeting]:
        return sorted(
            (
                meeting
                for meeting in self.rows.values()
                if meeting.starts_at <= window.now + window.lead
                and meeting.starts_at >= window.now - window.late
                and meeting.ends_at > window.now
                and meeting.settled_at is None
                and not meeting.skipped
                and meeting.attended
            ),
            key=lambda meeting: meeting.starts_at,
        )

    async def upcoming(self, account_id: str, now: datetime) -> list[CalendarMeeting]:
        return sorted(
            (
                meeting
                for meeting in self.rows.values()
                if meeting.account_id == account_id and meeting.ends_at > now
            ),
            key=lambda meeting: meeting.starts_at,
        )

    async def claim(self, meeting: CalendarMeeting, meeting_id: str, at: datetime) -> bool:
        key = (meeting.account_id, meeting.event_id)
        current = self.rows.get(key)
        if current is None or current.skipped or current.settled_at is not None:
            return False
        if not current.attended:
            return False
        if current.meeting_id not in (None, meeting_id):
            return False
        self.rows[key] = replace(current, meeting_id=meeting_id, updated_at=at)
        return True

    async def record_outcome(self, meeting: CalendarMeeting, outcome: str, at: datetime) -> None:
        key = (meeting.account_id, meeting.event_id)
        current = self.rows.get(key)
        if current is not None and current.settled_at is None:
            self.rows[key] = replace(current, outcome=outcome, updated_at=at)

    async def settle(
        self, meeting: CalendarMeeting, meeting_id: str, outcome: str, at: datetime
    ) -> None:
        key = (meeting.account_id, meeting.event_id)
        current = self.rows.get(key)
        if current is not None and current.meeting_id == meeting_id:
            self.rows[key] = replace(current, outcome=outcome, settled_at=at, updated_at=at)

    async def release(self, meeting: CalendarMeeting, meeting_id: str, at: datetime) -> None:
        key = (meeting.account_id, meeting.event_id)
        current = self.rows.get(key)
        if current is not None and current.meeting_id == meeting_id and current.settled_at is None:
            self.rows[key] = replace(current, meeting_id=None, updated_at=at)

    async def set_skipped(
        self, account_id: str, event_id: str, *, skipped: bool, at: datetime
    ) -> CalendarMeeting:
        current = self.rows.get((account_id, event_id))
        if current is None or current.meeting_id is not None:
            raise FakeYouError(ErrorCode.CALENDAR_MEETING_UNKNOWN, event_id=event_id)
        updated = replace(
            current, skipped=skipped, attended=current.attended or not skipped, updated_at=at
        )
        self.rows[(account_id, event_id)] = updated
        return updated

    @asynccontextmanager
    async def leading(self) -> AsyncGenerator[bool]:
        yield self.lead

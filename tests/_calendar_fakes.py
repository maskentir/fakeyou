from collections.abc import AsyncGenerator, Sequence
from contextlib import asynccontextmanager
from dataclasses import replace
from datetime import datetime, timedelta

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.db.calendar import CalendarEvent, CalendarMeeting, SyncWindow


class MemoryCalendarMeetings:
    def __init__(self, *, leading: bool = True) -> None:
        self.rows: dict[tuple[str, str], CalendarMeeting] = {}
        self.lead = leading

    async def sync(
        self, account_id: str, events: Sequence[CalendarEvent], window: SyncWindow
    ) -> None:
        kept = {event.event_id for event in events}
        for key, meeting in list(self.rows.items()):
            pending = meeting.meeting_id is None and meeting.outcome is None
            in_window = window.starts <= meeting.starts_at < window.ends
            if key[0] == account_id and in_window and pending and key[1] not in kept:
                del self.rows[key]
        for event in events:
            current = self.rows.get((account_id, event.event_id))
            if current is not None and (current.meeting_id or current.outcome):
                continue
            self.rows[(account_id, event.event_id)] = CalendarMeeting(
                account_id=account_id,
                event_id=event.event_id,
                title=event.title,
                meet_link=event.meet_link,
                starts_at=event.starts_at,
                ends_at=event.ends_at,
                skipped=current.skipped if current is not None else False,
                meeting_id=None,
                outcome=None,
                updated_at=window.at,
            )

    async def due(self, now: datetime, lead: timedelta) -> list[CalendarMeeting]:
        return sorted(
            (
                meeting
                for meeting in self.rows.values()
                if meeting.starts_at <= now + lead
                and meeting.ends_at > now
                and meeting.meeting_id is None
                and meeting.outcome is None
                and not meeting.skipped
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

    async def record(
        self, meeting: CalendarMeeting, *, meeting_id: str | None, outcome: str, at: datetime
    ) -> None:
        key = (meeting.account_id, meeting.event_id)
        self.rows[key] = replace(
            self.rows[key], meeting_id=meeting_id, outcome=outcome, updated_at=at
        )

    async def set_skipped(
        self, account_id: str, event_id: str, *, skipped: bool, at: datetime
    ) -> CalendarMeeting:
        current = self.rows.get((account_id, event_id))
        if current is None or current.meeting_id is not None:
            raise FakeYouError(ErrorCode.CALENDAR_MEETING_UNKNOWN, event_id=event_id)
        updated = replace(current, skipped=skipped, updated_at=at)
        self.rows[(account_id, event_id)] = updated
        return updated

    @asynccontextmanager
    async def leading(self) -> AsyncGenerator[bool]:
        yield self.lead

from dataclasses import replace
from datetime import UTC, datetime, timedelta

from cryptography.fernet import Fernet, MultiFernet

from fakeyou.api.calendar_scheduler import (
    JOINED,
    NO_JOIN_PROFILE,
    CalendarScheduler,
    SchedulerPorts,
    calendar_meeting_id,
)
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import is_identifier
from fakeyou.config.settings import Settings
from fakeyou.db.calendar import CalendarEvent, CalendarMeeting
from tests._account_fakes import MemoryAccounts
from tests._calendar_fakes import MemoryCalendarMeetings
from tests._session_status_fakes import MemoryOwnerModel, MemorySessionStatus
from tests.test_api_sessions import SESSION_PAYLOAD, seeded_accounts

NOW = datetime(2026, 12, 8, 9, tzinfo=UTC)
KEY = Fernet.generate_key()
LINK = "https://meet.google.com/abc-defg-hij"
SCOPES = "openid https://www.googleapis.com/auth/calendar.readonly"
PROFILE = {"persona": SESSION_PAYLOAD["persona"], "audio": True, "conversation": False}


def _event(event_id: str, minutes: float) -> CalendarEvent:
    starts = NOW + timedelta(minutes=minutes)
    return CalendarEvent(event_id, f"Meeting {event_id}", LINK, starts, starts + timedelta(hours=1))


class FakeCalendar:
    def __init__(self, events: list[CalendarEvent], error: FakeYouError | None = None) -> None:
        self.events_to_return = events
        self.error = error
        self.calls: list[str] = []

    async def events(
        self, refresh_token: str, starts: datetime, ends: datetime
    ) -> list[CalendarEvent]:
        del starts, ends
        self.calls.append(refresh_token)
        if self.error is not None:
            raise self.error
        return self.events_to_return


class World:
    def __init__(self, settings: Settings, source: FakeCalendar, *, leading: bool = True) -> None:
        self.accounts: MemoryAccounts = seeded_accounts()
        self.meetings = MemoryCalendarMeetings(leading=leading)
        self.sessions = MemorySessionStatus()
        self.source = source
        self.scheduler = CalendarScheduler(
            settings,
            SchedulerPorts(
                accounts=self.accounts,
                meetings=self.meetings,
                sessions=self.sessions,
                owner_models=MemoryOwnerModel(),
                source=source,
                cipher=MultiFernet([Fernet(KEY)]),
            ),
        )

    async def connect(self, *, profile: bool = True) -> None:
        sealed = Fernet(KEY).encrypt(b"1//refresh")
        await self.accounts.connect_calendar("demo_owner", sealed, SCOPES, NOW)
        if profile:
            await self.accounts.set_join_profile("demo_owner", "demo_twin", PROFILE)


async def test_a_meeting_about_to_start_is_joined_once_as_the_calendar_twin(
    settings: Settings,
) -> None:
    world = World(settings, FakeCalendar([_event("soon", 0.5), _event("later", 180)]))
    await world.connect()

    await world.scheduler.tick(NOW)
    await world.scheduler.tick(NOW + timedelta(seconds=30))

    soon = world.meetings.rows[("demo_owner", "soon")]
    later = world.meetings.rows[("demo_owner", "later")]
    status = await world.sessions.get(calendar_meeting_id(soon))
    assert (soon.outcome, soon.meeting_id) == (JOINED, calendar_meeting_id(soon))
    assert status is not None
    assert (status.owner_id, status.desired_state) == ("demo_owner", "joined")
    assert (later.outcome, later.meeting_id) == (None, None)
    assert len(world.sessions.rows) == 1
    assert world.source.calls == ["1//refresh"]


async def test_a_twin_without_a_join_profile_skips_with_a_reason(settings: Settings) -> None:
    world = World(settings, FakeCalendar([_event("soon", 0.5)]))
    await world.connect(profile=False)

    await world.scheduler.tick(NOW)

    assert world.meetings.rows[("demo_owner", "soon")].outcome == NO_JOIN_PROFILE
    assert world.sessions.rows == {}


async def test_a_skipped_meeting_is_left_alone(settings: Settings) -> None:
    world = World(settings, FakeCalendar([_event("soon", 0.5)]))
    await world.connect()
    await world.scheduler.tick(NOW - timedelta(minutes=10))
    await world.meetings.set_skipped("demo_owner", "soon", skipped=True, at=NOW)

    await world.scheduler.tick(NOW)

    assert world.meetings.rows[("demo_owner", "soon")].outcome is None
    assert world.sessions.rows == {}


async def test_an_account_limit_is_recorded_instead_of_joining(settings: Settings) -> None:
    settings.limits.meetings_per_day = 1
    world = World(settings, FakeCalendar([_event("first", 0.2), _event("second", 0.5)]))
    await world.connect()

    await world.scheduler.tick(NOW)

    outcomes = [world.meetings.rows[("demo_owner", key)].outcome for key in ("first", "second")]
    assert outcomes == [JOINED, str(ErrorCode.ACCOUNT_LIMIT_REACHED)]
    assert len(world.sessions.rows) == 1


async def test_a_failing_calendar_records_the_error_and_retries_next_tick(
    settings: Settings,
) -> None:
    failure = FakeYouError(ErrorCode.CALENDAR_SYNC_FAILED, reason="calendar access revoked")
    world = World(settings, FakeCalendar([], error=failure))
    await world.connect()

    await world.scheduler.tick(NOW)
    await world.scheduler.tick(NOW + timedelta(seconds=30))

    connection = await world.accounts.calendar("demo_owner")
    assert connection is not None
    assert connection.last_error == "calendar sync failed: calendar access revoked"
    assert connection.last_synced_at is None
    assert len(world.source.calls) == 2


async def test_a_token_sealed_with_an_unknown_key_is_reported(settings: Settings) -> None:
    world = World(settings, FakeCalendar([]))
    foreign = Fernet(Fernet.generate_key()).encrypt(b"1//refresh")
    await world.accounts.connect_calendar("demo_owner", foreign, SCOPES, NOW)

    await world.scheduler.tick(NOW)

    connection = await world.accounts.calendar("demo_owner")
    assert connection is not None
    assert connection.last_error == "calendar token unreadable"
    assert world.source.calls == []


async def test_a_replica_that_is_not_leading_does_nothing(settings: Settings) -> None:
    world = World(settings, FakeCalendar([_event("soon", 0.5)]), leading=False)
    await world.connect()

    await world.scheduler.tick(NOW)

    assert world.source.calls == []
    assert world.meetings.rows == {}


async def test_a_calendar_is_polled_no_more_often_than_configured(settings: Settings) -> None:
    world = World(settings, FakeCalendar([]))
    await world.connect()

    for seconds in (0, 30, 299, 300):
        await world.scheduler.tick(NOW + timedelta(seconds=seconds))

    assert len(world.source.calls) == 2


def test_the_calendar_meeting_id_is_stable_and_moves_with_the_start_time() -> None:
    meeting = CalendarMeeting(
        account_id="demo_owner",
        event_id="evt",
        title="t",
        meet_link=LINK,
        starts_at=NOW,
        ends_at=NOW + timedelta(hours=1),
        skipped=False,
        meeting_id=None,
        outcome=None,
        updated_at=NOW,
    )
    moved = replace(meeting, starts_at=NOW + timedelta(days=1))

    assert calendar_meeting_id(meeting) == calendar_meeting_id(replace(meeting, title="x"))
    assert calendar_meeting_id(meeting) != calendar_meeting_id(moved)
    assert is_identifier(calendar_meeting_id(meeting))

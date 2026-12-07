from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone

from cryptography.fernet import Fernet, MultiFernet

from fakeyou.api.calendar_scheduler import (
    JOINED,
    NO_JOIN_PROFILE,
    NO_TWIN,
    STOPPED,
    CalendarScheduler,
    SchedulerPorts,
    calendar_meeting_id,
)
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.identifiers import is_identifier
from fakeyou.config.settings import Settings
from fakeyou.db.calendar import CalendarEvent, CalendarMeeting
from fakeyou.db.session_status import PhaseUpdate
from tests._account_fakes import MemoryAccounts
from tests._calendar_fakes import MemoryCalendarMeetings
from tests._session_status_fakes import MemoryOwnerModel, MemorySessionStatus
from tests.test_api_sessions import SESSION_PAYLOAD, seeded_accounts

NOW = datetime(2026, 12, 8, 9, tzinfo=UTC)
KEY = Fernet.generate_key()
LINK = "https://meet.google.com/abc-defg-hij"
SCOPES = "openid https://www.googleapis.com/auth/calendar.readonly"
TWIN = "demo_twin"
PROFILE = {"persona": SESSION_PAYLOAD["persona"], "audio": True, "conversation": False}
JAKARTA = timezone(timedelta(hours=7))


def _event(event_id: str, minutes: float) -> CalendarEvent:
    starts = NOW + timedelta(minutes=minutes)
    return CalendarEvent(event_id, f"Meeting {event_id}", LINK, starts, starts + timedelta(hours=1))


class FakeCalendar:
    def __init__(self, events: list[CalendarEvent], error: Exception | None = None) -> None:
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
        self.sessions = MemorySessionStatus()
        self.accounts.sessions = self.sessions
        self.meetings = MemoryCalendarMeetings(leading=leading, sessions=self.sessions)
        self.source = source
        self.now = NOW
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
            clock=lambda: self.now,
        )

    async def tick(self, at: datetime) -> None:
        self.now = at
        await self.scheduler.tick()

    async def connect(self, *, profile: bool = True) -> None:
        sealed = Fernet(KEY).encrypt(b"1//refresh")
        await self.accounts.connect_calendar("demo_owner", sealed, SCOPES, NOW)
        if profile:
            await self.accounts.set_join_profile("demo_owner", "demo_twin", PROFILE)

    def row(self, event_id: str) -> CalendarMeeting:
        return self.meetings.rows[("demo_owner", event_id)]


async def test_a_meeting_about_to_start_is_joined_once_as_the_calendar_twin(
    settings: Settings,
) -> None:
    world = World(settings, FakeCalendar([_event("soon", 0.5), _event("later", 180)]))
    await world.connect()

    await world.tick(NOW)
    await world.tick(NOW + timedelta(seconds=30))

    soon, later = world.row("soon"), world.row("later")
    status = await world.sessions.get(calendar_meeting_id(soon, TWIN))
    assert (soon.outcome, soon.meeting_id, soon.settled_at) == (
        JOINED,
        calendar_meeting_id(soon, TWIN),
        NOW,
    )
    assert status is not None
    assert (status.owner_id, status.desired_state) == ("demo_owner", "joined")
    assert (later.outcome, later.meeting_id) == (None, None)
    assert len(world.sessions.rows) == 1
    assert world.sessions.scheduled == {calendar_meeting_id(soon, TWIN): soon.starts_at}
    assert world.sessions.payloads[calendar_meeting_id(soon, TWIN)]["title"] == "Meeting soon"


async def test_a_blank_or_long_event_title_still_starts_the_session(settings: Settings) -> None:
    blank = replace(_event("blank", 0.5), title="   ")
    untitled = replace(_event("untitled", 0.5), title="Untitled")
    long = replace(_event("long", 0.5), title="x" * 400)
    world = World(settings, FakeCalendar([blank, untitled, long]))
    settings.limits.live_meetings_per_account = 3
    await world.connect()

    await world.tick(NOW)

    titles = {
        event_id: world.sessions.payloads[calendar_meeting_id(world.row(event_id), TWIN)]["title"]
        for event_id in ("blank", "untitled", "long")
    }
    assert titles == {"blank": None, "untitled": None, "long": "x" * 300}


async def test_a_missing_join_profile_is_reported_and_retried_until_it_exists(
    settings: Settings,
) -> None:
    world = World(settings, FakeCalendar([_event("soon", 0.5)]))
    await world.connect(profile=False)

    await world.tick(NOW)
    reported = world.row("soon").outcome
    await world.accounts.set_join_profile("demo_owner", "demo_twin", PROFILE)
    await world.tick(NOW + timedelta(seconds=30))

    assert reported == NO_JOIN_PROFILE
    assert world.row("soon").outcome == JOINED


async def test_a_skipped_meeting_is_left_alone(settings: Settings) -> None:
    world = World(settings, FakeCalendar([_event("soon", 0.5)]))
    await world.connect()
    await world.tick(NOW - timedelta(minutes=10))
    await world.meetings.set_skipped("demo_owner", "soon", skipped=True, at=NOW)

    await world.tick(NOW)

    assert world.row("soon").outcome is None
    assert world.sessions.rows == {}


async def test_a_full_live_cap_is_retried_once_a_meeting_ends(settings: Settings) -> None:
    settings.limits.live_meetings_per_account = 1
    world = World(settings, FakeCalendar([_event("next", 0.5)]))
    await world.connect()
    await world.sessions.create("manual", "demo_owner", NOW, payload={})
    await world.sessions.desire("manual", "joined", NOW)
    await world.sessions.record_phase("manual", PhaseUpdate("active", NOW))

    await world.tick(NOW)
    refused = world.row("next")
    await world.sessions.record_phase(
        "manual", PhaseUpdate("ended", NOW, terminal_reason="stopped_by_owner")
    )
    await world.tick(NOW + timedelta(seconds=30))

    assert (refused.outcome, refused.settled_at) == (str(ErrorCode.ACCOUNT_LIMIT_REACHED), None)
    assert world.row("next").outcome == JOINED
    assert sum(world.accounts.usage.values()) == 1


async def test_a_session_created_before_a_crash_is_joined_without_a_second_start(
    settings: Settings,
) -> None:
    world = World(settings, FakeCalendar([_event("soon", 0.5)]))
    await world.connect()
    await world.tick(NOW - timedelta(minutes=10))
    meeting_id = calendar_meeting_id(world.row("soon"), TWIN)
    await world.meetings.claim(world.row("soon"), meeting_id, NOW)
    await world.sessions.create(meeting_id, "demo_owner", NOW, payload={"twin_id": TWIN})

    await world.tick(NOW)

    status = await world.sessions.get(meeting_id)
    assert status is not None
    assert status.desired_state == "joined"
    assert world.row("soon").outcome == JOINED
    assert world.accounts.usage == {}


async def test_a_session_the_owner_stopped_settles_without_rejoining(settings: Settings) -> None:
    world = World(settings, FakeCalendar([_event("soon", 0.5)]))
    await world.connect()
    await world.tick(NOW - timedelta(minutes=10))
    meeting_id = calendar_meeting_id(world.row("soon"), TWIN)
    await world.sessions.create(meeting_id, "demo_owner", NOW, payload={"twin_id": TWIN})
    await world.sessions.desire(meeting_id, "stopped", NOW)

    await world.tick(NOW)

    status = await world.sessions.get(meeting_id)
    assert status is not None
    assert status.desired_state == "stopped"
    assert world.row("soon").outcome == STOPPED


async def test_a_moved_meeting_is_joined_again_at_its_new_time(settings: Settings) -> None:
    source = FakeCalendar([_event("weekly", 0.5)])
    world = World(settings, source)
    await world.connect()
    await world.tick(NOW)
    first = world.row("weekly").meeting_id
    assert first is not None
    await world.sessions.record_phase(
        first, PhaseUpdate("ended", NOW, terminal_reason="stopped_by_owner")
    )

    source.events_to_return = [_event("weekly", 60 * 24)]
    await world.tick(NOW + timedelta(days=1) - timedelta(seconds=30))

    moved = world.row("weekly")
    assert (moved.outcome, moved.meeting_id) == (JOINED, calendar_meeting_id(moved, TWIN))
    assert moved.meeting_id != first
    assert len(world.sessions.rows) == 2


async def test_a_meeting_long_under_way_is_not_joined_late(settings: Settings) -> None:
    world = World(settings, FakeCalendar([_event("office-hours", -120)]))
    await world.connect()

    await world.tick(NOW)

    assert world.row("office-hours").outcome is None
    assert world.sessions.rows == {}


async def test_a_failing_calendar_records_the_error_and_backs_off(settings: Settings) -> None:
    failure = FakeYouError(ErrorCode.CALENDAR_SYNC_FAILED, reason="calendar access revoked")
    world = World(settings, FakeCalendar([], error=failure))
    await world.connect()

    for seconds in (0, 30, 299, 300):
        await world.tick(NOW + timedelta(seconds=seconds))

    connection = await world.accounts.calendar("demo_owner")
    assert connection is not None
    assert connection.last_error == "calendar sync failed: calendar access revoked"
    assert connection.last_synced_at is None
    assert len(world.source.calls) == 2


async def test_an_unexpected_sync_error_is_recorded_without_stopping_the_tick(
    settings: Settings,
) -> None:
    world = World(settings, FakeCalendar([], error=RuntimeError("boom")))
    await world.connect()

    await world.tick(NOW)

    connection = await world.accounts.calendar("demo_owner")
    assert connection is not None
    assert connection.last_error == "internal: RuntimeError"


async def test_a_token_sealed_with_an_unknown_key_is_reported(settings: Settings) -> None:
    world = World(settings, FakeCalendar([]))
    foreign = Fernet(Fernet.generate_key()).encrypt(b"1//refresh")
    await world.accounts.connect_calendar("demo_owner", foreign, SCOPES, NOW)

    await world.tick(NOW)

    connection = await world.accounts.calendar("demo_owner")
    assert connection is not None
    assert connection.last_error == "calendar token unreadable"
    assert world.source.calls == []


async def test_a_replica_that_is_not_leading_does_nothing(settings: Settings) -> None:
    world = World(settings, FakeCalendar([_event("soon", 0.5)]), leading=False)
    await world.connect()

    await world.tick(NOW)

    assert world.source.calls == []
    assert world.meetings.rows == {}


async def test_a_meeting_moved_while_the_twin_is_in_it_gets_no_second_twin(
    settings: Settings,
) -> None:
    source = FakeCalendar([_event("standup", 0.5)])
    world = World(settings, source)
    await world.connect()
    await world.tick(NOW)
    first = world.row("standup").meeting_id
    assert first is not None
    await world.sessions.record_phase(first, PhaseUpdate("active", NOW))

    source.events_to_return = [_event("standup", 10)]
    await world.tick(NOW + timedelta(minutes=6))

    assert world.row("standup").meeting_id == first
    assert world.row("standup").outcome == JOINED
    assert len(world.sessions.rows) == 1


async def test_a_refused_join_without_a_session_can_still_be_skipped(settings: Settings) -> None:
    settings.limits.meetings_per_day = 1
    world = World(settings, FakeCalendar([_event("first", 0.2), _event("second", 0.5)]))
    await world.connect()

    await world.tick(NOW)
    refused = world.row("second")
    skipped = await world.meetings.set_skipped("demo_owner", "second", skipped=True, at=NOW)

    assert (refused.outcome, refused.meeting_id) == (str(ErrorCode.ACCOUNT_LIMIT_REACHED), None)
    assert skipped.skipped is True


async def test_a_replacement_twin_takes_over_a_meeting_the_retired_twin_never_entered(
    settings: Settings,
) -> None:
    settings.limits.live_meetings_per_account = 1
    world = World(settings, FakeCalendar([_event("soon", 0.5)]))
    await world.connect()
    await world.sessions.create("manual", "demo_owner", NOW, payload={})
    await world.sessions.desire("manual", "joined", NOW)
    await world.tick(NOW)
    first = world.row("soon").meeting_id
    assert first is not None
    await world.accounts.retire_twin("demo_owner", TWIN, NOW)
    await world.sessions.record_phase(
        "manual", PhaseUpdate("ended", NOW, terminal_reason="stopped_by_owner")
    )
    await world.tick(NOW + timedelta(seconds=10))
    orphaned = world.row("soon").outcome
    persona = {**PROFILE["persona"], "twin_id": "other_twin"}
    await world.accounts.set_join_profile(
        "demo_owner", "other_twin", {**PROFILE, "persona": persona}
    )
    await world.accounts.set_calendar("demo_owner", auto_join=True, twin_id="other_twin")

    await world.tick(NOW + timedelta(seconds=20))

    taken = world.row("soon")
    previous = await world.sessions.get(first)
    assert orphaned == NO_TWIN
    assert (taken.outcome, taken.meeting_id) == (
        JOINED,
        calendar_meeting_id(taken, "other_twin"),
    )
    assert previous is not None
    assert previous.desired_state == "stopped"


def test_the_calendar_meeting_id_is_stable_across_zones_and_moves_with_the_start() -> None:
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
    in_jakarta = replace(meeting, starts_at=NOW.astimezone(JAKARTA))
    moved = replace(meeting, starts_at=NOW + timedelta(days=1))

    renamed = replace(meeting, title="x")
    assert calendar_meeting_id(meeting, TWIN) == calendar_meeting_id(renamed, TWIN)
    assert calendar_meeting_id(meeting, TWIN) == calendar_meeting_id(in_jakarta, TWIN)
    assert calendar_meeting_id(meeting, TWIN) != calendar_meeting_id(moved, TWIN)
    assert is_identifier(calendar_meeting_id(meeting, TWIN))
    assert calendar_meeting_id(meeting, TWIN) != calendar_meeting_id(meeting, "other_twin")

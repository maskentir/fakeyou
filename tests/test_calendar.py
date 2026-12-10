from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet, MultiFernet
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from fakeyou.api.calendar import calendar_meetings
from fakeyou.api.sign_in import token_cipher
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import Settings
from fakeyou.db.accounts import AccountStore, NewAccount
from fakeyou.db.calendar import CalendarEvent, CalendarMeetingStore, DueWindow, SyncWindow
from fakeyou.db.session_status import PhaseUpdate, SessionStatusStore
from tests._calendar_fakes import MemoryCalendarMeetings
from tests._error_support import message_pattern
from tests.test_api_sessions import ApiHarness

AT = datetime(2026, 12, 7, 9, tzinfo=UTC)
SCOPES = "openid email https://www.googleapis.com/auth/calendar.readonly"
LINK = "https://meet.google.com/abc-defg-hij"


KEY = Fernet.generate_key()


class CalendarHarness(ApiHarness):
    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.revoked: list[str] = []
        self.app.state.token_cipher = MultiFernet([Fernet(KEY)])
        self.app.state.grant_revoker = self.revoke

    async def revoke(self, refresh_token: str) -> None:
        self.revoked.append(refresh_token)


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[CalendarHarness]:
    harness = CalendarHarness(settings)
    try:
        yield harness
    finally:
        await harness.aclose()


def _sealed(token: str) -> bytes:
    return Fernet(KEY).encrypt(token.encode())


async def test_a_calendar_reads_as_not_connected_until_sign_in_grants_it(
    api: CalendarHarness,
) -> None:
    before = await api.get("/v1/calendar")
    await api.accounts.connect_calendar("demo_owner", b"sealed", SCOPES, AT)
    after = await api.get("/v1/calendar")

    assert before.json()["error"]["code"] == "calendar.not_connected"
    assert after.json()["auto_join"] is True
    assert after.json()["twin_id"] == "demo_twin"
    assert "sealed" not in after.text
    assert "refresh_token" not in after.json()


async def test_the_owner_picks_the_calendar_twin_among_their_own(api: CalendarHarness) -> None:
    await api.accounts.connect_calendar("demo_owner", b"sealed", SCOPES, AT)

    chosen = await api.put("/v1/calendar", json={"auto_join": False, "twin_id": "other_twin"})
    foreign = await api.put("/v1/calendar", json={"auto_join": True, "twin_id": "rival_twin"})

    assert (chosen.json()["auto_join"], chosen.json()["twin_id"]) == (False, "other_twin")
    assert foreign.json()["error"]["code"] == "twin.unknown"
    connection = await api.accounts.calendar("demo_owner")
    assert connection is not None
    assert connection.twin_id == "other_twin"


async def test_forgetting_the_calendar_revokes_the_grant_at_google(api: CalendarHarness) -> None:
    await api.accounts.connect_calendar("demo_owner", _sealed("1//first"), SCOPES, AT)
    forgotten = await api.delete("/v1/calendar")
    unconnected = await api.put("/v1/calendar", json={"auto_join": True})
    await api.accounts.connect_calendar("demo_owner", _sealed("1//second"), SCOPES, AT)
    await api.delete("/v1/me/credentials")

    assert forgotten.status_code == 204
    assert "consent=1" in unconnected.json()["error"]["message"]
    assert api.revoked == ["1//first", "1//second"]
    assert await api.accounts.calendar("demo_owner") is None


async def test_a_token_that_no_longer_decrypts_is_forgotten_without_a_revocation(
    api: CalendarHarness,
) -> None:
    foreign = Fernet(Fernet.generate_key()).encrypt(b"1//lost")
    await api.accounts.connect_calendar("demo_owner", foreign, SCOPES, AT)

    response = await api.delete("/v1/calendar")

    assert response.status_code == 204
    assert api.revoked == []
    assert await api.accounts.calendar("demo_owner") is None


async def test_retiring_the_calendar_twin_unsets_it(api: CalendarHarness) -> None:
    await api.accounts.connect_calendar("demo_owner", _sealed("1//r"), SCOPES, AT)
    await api.put("/v1/calendar", json={"auto_join": True, "twin_id": "other_twin"})

    await api.delete("/v1/twins/other_twin")

    assert (await api.get("/v1/calendar")).json()["twin_id"] is None


def test_a_rotated_key_still_opens_tokens_sealed_with_the_old_one(settings: Settings) -> None:
    old, new = Fernet.generate_key().decode(), Fernet.generate_key().decode()
    settings.sign_in.token_key = SecretStr(f"{new},{old}")
    sealed_before = Fernet(old.encode()).encrypt(b"1//r")

    cipher = token_cipher(settings.sign_in)

    assert cipher.decrypt(sealed_before) == b"1//r"
    assert Fernet(new.encode()).decrypt(cipher.encrypt(b"1//s")) == b"1//s"


async def test_a_calendar_connection_round_trips_in_postgresql(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(NewAccount("rani", "rani@example.com", "Rani"), AT)
    await store.create_twin("rani", "rani_twin", "Rani Twin", AT)
    await store.create_twin("rani", "spare_twin", "Spare Twin", AT + timedelta(minutes=1))

    first = await store.connect_calendar("rani", b"one", SCOPES, AT)
    preferred = await store.set_calendar("rani", auto_join=False, twin_id="rani_twin")
    renewed = await store.connect_calendar("rani", b"two", SCOPES, AT)
    await store.retire_twin("rani", "rani_twin", AT)
    unset = await store.calendar("rani")
    await store.issue_token("rani", "cli", AT)
    await store.revoke_credentials("rani", AT)

    assert (first.auto_join, first.refresh_token, first.twin_id) == (True, b"one", "rani_twin")
    assert (preferred.auto_join, preferred.twin_id) == (False, "rani_twin")
    assert (renewed.refresh_token, renewed.auto_join, renewed.twin_id) == (
        b"two",
        False,
        "rani_twin",
    )
    assert unset is not None
    assert unset.twin_id is None
    assert await store.calendar("rani") is None


def _event(
    event_id: str, minutes: float, around: datetime = AT, *, attended: bool = True
) -> CalendarEvent:
    starts = around + timedelta(minutes=minutes)
    return CalendarEvent(
        event_id, event_id.title(), LINK, starts, starts + timedelta(hours=1), attended
    )


async def test_an_owner_lists_and_skips_upcoming_calendar_meetings(api: CalendarHarness) -> None:
    meetings = MemoryCalendarMeetings()
    api.app.dependency_overrides[calendar_meetings] = lambda: meetings
    now = datetime.now(UTC)
    window = SyncWindow(now, now + timedelta(days=1), now)
    upcoming = [
        _event("standup", 60, now),
        _event("review", 120, now),
        _event("brief-check", 180, now, attended=False),
    ]
    await meetings.sync("demo_owner", upcoming, window)
    await meetings.sync("rival_owner", [_event("rival", 60, now)], window)

    listed = await api.get("/v1/calendar/meetings")
    skipped = await api.post("/v1/calendar/meetings/standup/skip")
    unskipped = await api.post("/v1/calendar/meetings/standup/unskip")
    foreign = await api.post("/v1/calendar/meetings/rival/skip")

    assert [meeting["event_id"] for meeting in listed.json()] == [
        "standup",
        "review",
        "brief-check",
    ]
    assert [meeting["attended"] for meeting in listed.json()] == [True, True, False]
    assert (skipped.json()["skipped"], unskipped.json()["skipped"]) == (True, False)
    assert foreign.json()["error"]["code"] == "calendar.meeting_unknown"


async def test_calendar_meetings_claim_settle_move_and_skip_in_postgresql(
    migrated_async_engine: AsyncEngine,
) -> None:
    accounts = AccountStore(migrated_async_engine)
    await accounts.create_account(NewAccount("rani", "rani@example.com", "Rani"), AT)
    store = CalendarMeetingStore(migrated_async_engine)
    window = SyncWindow(AT, AT + timedelta(days=1), AT)
    due_now = DueWindow(AT, timedelta(minutes=2), timedelta(minutes=5))

    await store.sync("rani", [_event("standup", 1), _event("review", 120)], window)
    [due] = await store.due(due_now)
    claimed = await store.claim(due, "cal_1", AT)
    stolen = await store.claim(due, "cal_2", AT)
    await store.record_outcome(due, "account.limit_reached", AT)
    [still_due] = await store.due(due_now)
    await store.settle(due, "cal_1", "joined", AT)
    settled_due = await store.due(due_now)
    await store.sync("rani", [_event("standup", 1), _event("review", 120)], window)
    unmoved = next(m for m in await store.upcoming("rani", AT) if m.event_id == "standup")
    await store.sync("rani", [_event("standup", 60 * 23), _event("review", 120)], window)
    moved = next(m for m in await store.upcoming("rani", AT) if m.event_id == "standup")
    skipped = await store.set_skipped("rani", "review", skipped=True, at=AT)
    await store.sync("rani", [], window)
    kept = [m.event_id for m in await store.upcoming("rani", AT)]

    assert (claimed, stolen) == (True, False)
    assert (still_due.event_id, still_due.outcome) == ("standup", "account.limit_reached")
    assert settled_due == []
    assert (unmoved.meeting_id, unmoved.outcome, unmoved.settled_at) == ("cal_1", "joined", AT)
    assert (moved.meeting_id, moved.outcome, moved.settled_at) == (None, None, None)
    assert skipped.skipped is True
    assert kept == ["review"]


async def test_unattended_meetings_are_listed_but_never_due_in_postgresql(
    migrated_async_engine: AsyncEngine,
) -> None:
    accounts = AccountStore(migrated_async_engine)
    await accounts.create_account(NewAccount("rani", "rani@example.com", "Rani"), AT)
    store = CalendarMeetingStore(migrated_async_engine)
    window = SyncWindow(AT, AT + timedelta(days=1), AT)
    due_now = DueWindow(AT, timedelta(minutes=2), timedelta(minutes=5))

    await store.sync(
        "rani",
        [_event("attended", 1), _event("unattended", 1, attended=False)],
        window,
    )

    assert [m.event_id for m in await store.due(due_now)] == ["attended"]
    listed = await store.upcoming("rani", AT)
    assert [(m.event_id, m.attended) for m in listed] == [
        ("attended", True),
        ("unattended", False),
    ]

    await store.sync("rani", [_event("unattended", 1, attended=True)], window)
    assert [m.event_id for m in await store.due(due_now)] == ["unattended"]
    assert [(m.event_id, m.attended) for m in await store.upcoming("rani", AT)] == [
        ("unattended", True)
    ]

    await store.sync("rani", [_event("unattended", 1, attended=False)], window)
    assert [m.event_id for m in await store.due(due_now)] == []
    assert [(m.event_id, m.attended) for m in await store.upcoming("rani", AT)] == [
        ("unattended", False)
    ]

    sent = await store.set_skipped("rani", "unattended", skipped=False, at=AT)
    assert sent.attended is True
    assert [m.event_id for m in await store.due(due_now)] == ["unattended"]


async def test_a_meeting_moved_while_its_session_runs_keeps_that_session(
    migrated_async_engine: AsyncEngine,
) -> None:
    accounts = AccountStore(migrated_async_engine)
    await accounts.create_account(NewAccount("rani", "rani@example.com", "Rani"), AT)
    sessions = SessionStatusStore(migrated_async_engine)
    store = CalendarMeetingStore(migrated_async_engine)
    window = SyncWindow(AT, AT + timedelta(days=1), AT)
    await store.sync("rani", [_event("standup", 1)], window)
    [due] = await store.due(DueWindow(AT, timedelta(minutes=2), timedelta(minutes=5)))
    await store.claim(due, "cal_live", AT)
    await sessions.create("cal_live", "rani", AT)
    await store.settle(due, "cal_live", "joined", AT)

    await store.sync("rani", [_event("standup", 15)], window)
    kept = (await store.upcoming("rani", AT))[0]
    await sessions.record_phase(
        "cal_live", PhaseUpdate("ended", AT, terminal_reason="stopped_by_owner")
    )
    await store.sync("rani", [_event("standup", 30)], window)
    reset = (await store.upcoming("rani", AT))[0]

    assert (kept.meeting_id, kept.settled_at, kept.starts_at) == (
        "cal_live",
        AT,
        AT + timedelta(minutes=15),
    )
    assert (reset.meeting_id, reset.settled_at) == (None, None)


async def test_a_released_claim_lets_the_owner_skip_again(
    migrated_async_engine: AsyncEngine,
) -> None:
    accounts = AccountStore(migrated_async_engine)
    await accounts.create_account(NewAccount("rani", "rani@example.com", "Rani"), AT)
    store = CalendarMeetingStore(migrated_async_engine)
    await store.sync("rani", [_event("standup", 1)], SyncWindow(AT, AT + timedelta(days=1), AT))
    [due] = await store.due(DueWindow(AT, timedelta(minutes=2), timedelta(minutes=5)))
    await store.claim(due, "cal_1", AT)

    await store.release(due, "cal_1", AT)
    skipped = await store.set_skipped("rani", "standup", skipped=True, at=AT)

    assert (skipped.skipped, skipped.meeting_id) == (True, None)


async def test_a_meeting_claimed_for_joining_can_no_longer_be_skipped(
    migrated_async_engine: AsyncEngine,
) -> None:
    accounts = AccountStore(migrated_async_engine)
    await accounts.create_account(NewAccount("rani", "rani@example.com", "Rani"), AT)
    store = CalendarMeetingStore(migrated_async_engine)
    await store.sync("rani", [_event("standup", 1)], SyncWindow(AT, AT + timedelta(days=1), AT))
    [due] = await store.due(DueWindow(AT, timedelta(minutes=2), timedelta(minutes=5)))

    await store.claim(due, "cal_1", AT)

    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.CALENDAR_MEETING_UNKNOWN)):
        await store.set_skipped("rani", "standup", skipped=True, at=AT)


async def test_only_one_replica_leads_the_calendar_scheduler(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = CalendarMeetingStore(migrated_async_engine)

    async with store.leading() as first, store.leading() as second:
        both = (first, second)
    async with store.leading() as after:
        released = after

    assert both == (True, False)
    assert released is True

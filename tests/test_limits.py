import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from fakeyou.api.ratelimit import FailedSignIns
from fakeyou.catalog.errors import FakeYouError
from fakeyou.config.settings import Settings
from fakeyou.db.accounts import AccountStore, NewAccount
from fakeyou.db.session_status import JoinLimits, LiveWindow, PhaseUpdate, SessionStatusStore
from tests._session_status_fakes import generous_limits
from tests.test_api_sessions import SESSION_PAYLOAD, ApiHarness

TODAY = datetime(2026, 12, 7, tzinfo=UTC).date()


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[ApiHarness]:
    settings.limits.meetings_per_day = 2
    settings.limits.live_meetings_per_account = 1
    settings.limits.twins_per_account = 3
    settings.limits.failed_sign_ins_per_minute = 2
    harness = ApiHarness(settings)
    try:
        yield harness
    finally:
        await harness.aclose()


def _meeting(meeting_id: str) -> dict[str, object]:
    return {**SESSION_PAYLOAD, "meeting_id": meeting_id}


async def test_new_meetings_stop_at_the_daily_limit(api: ApiHarness) -> None:
    created = [
        (await api.post("/v1/sessions", json=_meeting(f"m-{index}"))).status_code
        for index in range(3)
    ]
    refused = await api.post("/v1/sessions", json=_meeting("m-9"))

    assert created == [201, 201, 429]
    assert refused.json()["error"] == {
        "code": "account.limit_reached",
        "message": "account limit reached: 2 meetings per day",
    }


async def test_an_admin_is_not_held_to_the_daily_limit(api: ApiHarness) -> None:
    api.accounts.seed_twin("demo_admin", "admin_twin", datetime.now(UTC))
    persona = {**SESSION_PAYLOAD["persona"], "owner_id": "demo_admin", "twin_id": "admin_twin"}
    payload = {
        **SESSION_PAYLOAD,
        "owner_id": "demo_admin",
        "twin_id": "admin_twin",
        "persona": persona,
        "brief": None,
    }

    statuses = [
        (
            await api.post(
                "/v1/sessions", principal="admin", json={**payload, "meeting_id": f"a-{index}"}
            )
        ).status_code
        for index in range(3)
    ]

    assert statuses == [201, 201, 201]


async def test_only_one_meeting_joins_at_a_time(api: ApiHarness) -> None:
    first = (await api.post("/v1/sessions", json=_meeting("m-1"))).json()["meeting_id"]
    second = (await api.post("/v1/sessions", json=_meeting("m-2"))).json()["meeting_id"]

    joined = await api.post(f"/v1/sessions/{first}/join")
    refused = await api.post(f"/v1/sessions/{second}/join")
    await api.post(f"/v1/sessions/{first}/stop")
    after_stop = await api.post(f"/v1/sessions/{second}/join")

    assert joined.status_code == 202
    assert refused.json()["error"]["message"] == ("account limit reached: 1 live meetings at once")
    assert after_stop.status_code == 202


async def test_twins_stop_at_the_account_limit(api: ApiHarness) -> None:
    added = await api.post("/v1/twins", json={"display_name": "Third"})
    refused = await api.post("/v1/twins", json={"display_name": "Fourth"})

    assert added.status_code == 201
    assert refused.json()["error"]["message"] == "account limit reached: 3 twins per account"


async def test_wrong_credentials_slow_down_without_locking_out_a_correct_token(
    api: ApiHarness,
) -> None:
    anonymous = [(await api.get("/v1/me", principal=None)).status_code for _ in range(3)]
    wrong = [
        (await api.get("/v1/me", headers={"Authorization": "Bearer fyt_wrong"})).status_code
        for _ in range(3)
    ]
    correct = await api.get("/v1/me")

    assert anonymous == [401, 401, 401]
    assert wrong == [401, 401, 429]
    assert correct.status_code == 200


def test_the_failure_counter_forgets_expired_addresses_and_groups_ipv6_networks() -> None:
    failures = FailedSignIns(5)
    for index in range(10_000):
        failures.record(f"10.0.{index // 256}.{index % 256}", at=0.0)
    failures.record("2001:db8::1", at=120.0)
    failures.record("2001:db8::2", at=120.0)

    assert failures.tracked_addresses == 1


async def test_a_meeting_cannot_ask_to_run_longer_than_the_configured_maximum(
    api: ApiHarness,
) -> None:
    longest = api.settings.meeting.session_duration_seconds

    refused = await api.post("/v1/sessions", json={**_meeting("m-1"), "duration": longest + 1})

    assert refused.json()["error"]["code"] == "account.limit_reached"
    assert await api.status.get("m-1") is None


async def test_a_refused_create_spends_no_meeting(api: ApiHarness) -> None:
    await api.post("/v1/sessions", json=_meeting("m-1"))
    duplicates = [
        (await api.post("/v1/sessions", json=_meeting("m-1"))).status_code for _ in range(3)
    ]
    second = await api.post("/v1/sessions", json=_meeting("m-2"))
    over = await api.post("/v1/sessions", json=_meeting("m-3"))

    assert duplicates == [409, 409, 409]
    assert second.status_code == 201
    assert over.status_code == 429
    assert await api.status.get("m-3") is None


async def test_a_daily_allowance_is_spent_atomically_per_day_and_kind(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(NewAccount("rani", "rani@example.com", "Rani"), datetime.now(UTC))

    today = [await store.spend_allowance("rani", "debrief", TODAY, 2) for _ in range(3)]
    other_kind = await store.spend_allowance("rani", "answer", TODAY, 2)
    tomorrow = await store.spend_allowance("rani", "debrief", TODAY + timedelta(days=1), 2)

    assert today == [True, True, False]
    assert (other_kind, tomorrow) == (True, True)
    assert await store.usage_on("rani", TODAY) == {"debrief": 2, "answer": 1}
    assert await store.usage_on("rani", TODAY + timedelta(days=1)) == {"debrief": 1}


async def test_live_minutes_are_reserved_at_join_and_refused_once_spent(
    api: ApiHarness,
) -> None:
    api.settings.limits.live_minutes_per_day = 10
    now = datetime.now(UTC)
    await api.status.create("earlier", "demo_owner", now, payload={})
    await api.status.desire("earlier", "joined", now)
    await api.status.record_phase("earlier", PhaseUpdate("admitted", now - timedelta(minutes=8)))
    await api.status.record_phase(
        "earlier", PhaseUpdate("ended", now, terminal_reason="ended_by_host")
    )

    first = (await api.post("/v1/sessions", json=_meeting("m-1"))).json()["meeting_id"]
    joined = await api.post(f"/v1/sessions/{first}/join")
    capped = await api.status.get(first)
    refused = await api.post("/v1/sessions", json=_meeting("m-2"))

    assert joined.status_code == 202
    assert capped is not None
    assert capped.live_seconds_cap is not None
    assert 115 <= capped.live_seconds_cap <= 120
    assert refused.json()["error"]["message"] == "account limit reached: 10 live minutes per day"


async def test_sessions_created_early_cannot_all_join_past_the_daily_minutes(
    api: ApiHarness,
) -> None:
    api.settings.limits.live_minutes_per_day = 3
    api.settings.limits.live_meetings_per_account = 5
    created = [
        (await api.post("/v1/sessions", json=_meeting(f"m-{index}"))).json()["meeting_id"]
        for index in range(2)
    ]

    first = await api.post(f"/v1/sessions/{created[0]}/join")
    second = await api.post(f"/v1/sessions/{created[1]}/join")

    assert first.status_code == 202
    assert second.json()["error"]["message"] == "account limit reached: 3 live minutes per day"


async def _spend_two_minutes(api: ApiHarness, owner_id: str) -> None:
    now = datetime.now(UTC)
    meeting_id = f"spent-{owner_id}"
    await api.status.create(meeting_id, owner_id, now, payload={})
    await api.status.desire(meeting_id, "joined", now)
    await api.status.record_phase(meeting_id, PhaseUpdate("admitted", now - timedelta(minutes=2)))
    await api.status.record_phase(
        meeting_id, PhaseUpdate("ended", now, terminal_reason="ended_by_host")
    )


async def test_an_admin_joins_past_the_live_minutes_that_stop_an_owner(api: ApiHarness) -> None:
    api.settings.limits.live_minutes_per_day = 1
    api.accounts.seed_twin("demo_admin", "admin_twin", datetime.now(UTC))
    await _spend_two_minutes(api, "demo_admin")
    await _spend_two_minutes(api, "demo_owner")
    persona = {**SESSION_PAYLOAD["persona"], "owner_id": "demo_admin", "twin_id": "admin_twin"}
    payload = {
        **SESSION_PAYLOAD,
        "owner_id": "demo_admin",
        "twin_id": "admin_twin",
        "persona": persona,
        "brief": None,
        "meeting_id": "admin-1",
    }

    created = await api.post("/v1/sessions", principal="admin", json=payload)
    joined = await api.post("/v1/sessions/admin-1/join", principal="admin")
    status = await api.status.get("admin-1")
    refused = await api.post("/v1/sessions", json=_meeting("owner-1"))

    assert (created.status_code, joined.status_code) == (201, 202)
    assert status is not None
    assert (status.desired_state, status.live_seconds_cap) == ("joined", None)
    assert refused.json()["error"]["message"] == "account limit reached: 1 live minutes per day"


async def test_a_stored_cap_outranks_the_requested_duration_in_postgresql(
    migrated_async_engine: AsyncEngine,
) -> None:
    sessions = SessionStatusStore(migrated_async_engine)
    now = datetime(2026, 12, 8, 2, tzinfo=UTC)
    window = LiveWindow(since=now - timedelta(hours=2), now=now, default_duration=7200.0)
    await sessions.create(
        "uncapped", "adi", now - timedelta(minutes=10), payload={"duration": 900.0}
    )
    await sessions.record_phase("uncapped", PhaseUpdate("admitted", now - timedelta(minutes=5)))
    await sessions.create("capped", "adi", now, payload={"duration": 3600.0})
    limits = JoinLimits(live_meetings=5, live_seconds=2100.0, window=window)

    joined = await sessions.join_within("capped", "adi", limits, now)
    seconds = await sessions.committed_seconds("adi", window)

    assert joined is not None
    assert joined.live_seconds_cap == pytest.approx(1200.0)
    assert seconds == pytest.approx(900.0 + 1200.0)


async def test_committed_seconds_count_today_spent_and_reserved_in_postgresql(
    migrated_async_engine: AsyncEngine,
) -> None:
    sessions = SessionStatusStore(migrated_async_engine)
    midnight = datetime(2026, 12, 8, tzinfo=UTC)
    now = midnight + timedelta(hours=2)
    window = LiveWindow(since=midnight, now=now, default_duration=7200.0)
    for meeting_id in ("overnight", "ended", "yesterday", "live", "waiting", "never"):
        await sessions.create(meeting_id, "rani", midnight - timedelta(hours=3))
    await sessions.record_phase("overnight", PhaseUpdate("admitted", midnight - timedelta(hours=1)))
    await sessions.record_phase(
        "overnight",
        PhaseUpdate("ended", midnight + timedelta(minutes=30), terminal_reason="ended_by_host"),
    )
    await sessions.record_phase("ended", PhaseUpdate("admitted", midnight + timedelta(hours=1)))
    await sessions.record_phase(
        "ended",
        PhaseUpdate(
            "ended", midnight + timedelta(hours=1, minutes=10), terminal_reason="ended_by_host"
        ),
    )
    await sessions.record_phase("yesterday", PhaseUpdate("admitted", midnight - timedelta(hours=2)))
    await sessions.record_phase(
        "yesterday",
        PhaseUpdate("ended", midnight - timedelta(hours=1), terminal_reason="ended_by_host"),
    )
    await sessions.join_within("live", "rani", generous_limits(5, now), now)
    await sessions.record_phase("live", PhaseUpdate("active", now - timedelta(minutes=5)))
    await sessions.join_within("waiting", "rani", generous_limits(5, now), now)

    seconds = await sessions.committed_seconds("rani", window)

    assert seconds == pytest.approx((30 + 10) * 60 + 7200 + 7200)


async def test_parallel_twin_creates_stop_at_the_cap_in_postgresql(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(NewAccount("rani", "rani@example.com", "Rani"), datetime.now(UTC))

    async def attempt(index: int) -> str:
        try:
            await store.create_twin_within(
                "rani", f"twin_{index}", "Twin", datetime.now(UTC), limit=2
            )
        except FakeYouError as refused:
            return str(refused.code)
        return "created"

    outcomes = await asyncio.gather(*(attempt(index) for index in range(5)))

    assert sorted(outcomes) == ["account.limit_reached"] * 3 + ["created"] * 2

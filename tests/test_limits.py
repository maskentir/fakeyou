from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from fakeyou.config.settings import Settings
from fakeyou.db.accounts import AccountStore, NewAccount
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


async def test_wrong_credentials_lock_the_address_before_any_lookup(api: ApiHarness) -> None:
    anonymous = [(await api.get("/v1/me", principal=None)).status_code for _ in range(3)]
    wrong = [
        (await api.get("/v1/me", headers={"Authorization": "Bearer fyt_wrong"})).status_code
        for _ in range(2)
    ]
    locked = await api.get("/v1/me")

    assert anonymous == [401, 401, 401]
    assert wrong == [401, 401]
    assert locked.status_code == 429
    assert locked.json()["error"]["code"] == "api.rate_limited"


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

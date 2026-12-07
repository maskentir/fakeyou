from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from fakeyou.config.settings import Settings
from fakeyou.db.accounts import AccountStore, NewAccount
from tests.test_api_sessions import ApiHarness

AT = datetime(2026, 12, 7, 9, tzinfo=UTC)
SCOPES = "openid email https://www.googleapis.com/auth/calendar.readonly"


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[ApiHarness]:
    harness = ApiHarness(settings)
    try:
        yield harness
    finally:
        await harness.aclose()


async def test_a_calendar_reads_as_not_connected_until_sign_in_grants_it(
    api: ApiHarness,
) -> None:
    before = await api.get("/v1/calendar")
    await api.accounts.connect_calendar("demo_owner", b"sealed", SCOPES, AT)
    after = await api.get("/v1/calendar")

    assert before.json()["error"]["code"] == "calendar.not_connected"
    assert after.json()["auto_join"] is True
    assert after.json()["twin_id"] is None
    assert "sealed" not in after.text
    assert "refresh_token" not in after.json()


async def test_the_owner_picks_the_calendar_twin_among_their_own(api: ApiHarness) -> None:
    await api.accounts.connect_calendar("demo_owner", b"sealed", SCOPES, AT)

    chosen = await api.put("/v1/calendar", json={"auto_join": False, "twin_id": "other_twin"})
    foreign = await api.put("/v1/calendar", json={"auto_join": True, "twin_id": "rival_twin"})

    assert (chosen.json()["auto_join"], chosen.json()["twin_id"]) == (False, "other_twin")
    assert foreign.json()["error"]["code"] == "twin.unknown"
    connection = await api.accounts.calendar("demo_owner")
    assert connection is not None
    assert connection.twin_id == "other_twin"


async def test_forgetting_the_calendar_and_revoking_credentials_drop_the_token(
    api: ApiHarness,
) -> None:
    await api.accounts.connect_calendar("demo_owner", b"sealed", SCOPES, AT)
    forgotten = await api.delete("/v1/calendar")
    unconnected = await api.put("/v1/calendar", json={"auto_join": True})
    await api.accounts.connect_calendar("demo_owner", b"sealed", SCOPES, AT)
    await api.delete("/v1/me/credentials")

    assert forgotten.status_code == 204
    assert unconnected.json()["error"]["code"] == "calendar.not_connected"
    assert await api.accounts.calendar("demo_owner") is None


async def test_a_calendar_connection_round_trips_in_postgresql(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(NewAccount("rani", "rani@example.com", "Rani"), AT)
    await store.create_twin("rani", "rani_twin", "Rani Twin", AT)

    first = await store.connect_calendar("rani", b"one", SCOPES, AT)
    preferred = await store.set_calendar("rani", auto_join=False, twin_id="rani_twin")
    renewed = await store.connect_calendar("rani", b"two", SCOPES, AT)
    await store.issue_token("rani", "cli", AT)
    await store.revoke_credentials("rani", AT)

    assert (first.auto_join, first.refresh_token) == (True, b"one")
    assert (preferred.auto_join, preferred.twin_id) == (False, "rani_twin")
    assert (renewed.refresh_token, renewed.auto_join, renewed.twin_id) == (
        b"two",
        False,
        "rani_twin",
    )
    assert await store.calendar("rani") is None

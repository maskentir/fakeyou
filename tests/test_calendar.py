from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from cryptography.fernet import Fernet, MultiFernet
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncEngine

from fakeyou.api.sign_in import token_cipher
from fakeyou.config.settings import Settings
from fakeyou.db.accounts import AccountStore, NewAccount
from tests.test_api_sessions import ApiHarness

AT = datetime(2026, 12, 7, 9, tzinfo=UTC)
SCOPES = "openid email https://www.googleapis.com/auth/calendar.readonly"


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

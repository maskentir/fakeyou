import asyncio
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.db.accounts import TOKEN_PREFIX, AccountStore, NewAccount, secret_digest
from fakeyou.db.session_status import PhaseUpdate, SessionStatusStore
from fakeyou.db.tables import owner_lock
from tests._error_support import message_pattern

NOW = datetime(2026, 12, 7, 9, 0, tzinfo=UTC)
LATER = NOW + timedelta(hours=1)
RANI = NewAccount("rani", "Rani@Example.com", "Rani")
ADI = NewAccount("adi", "adi@example.com", "Adi")


async def test_an_account_is_created_once_by_id_and_by_email(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)

    created = await store.create_account(RANI, NOW)

    assert (created.email, created.is_admin, created.google_subject) == (
        "rani@example.com",
        False,
        None,
    )
    assert await store.account_by_email("RANI@example.com") == created
    for duplicate in (RANI, NewAccount("other", "rani@example.com", "Other")):
        with pytest.raises(
            FakeYouError, match=message_pattern(ErrorCode.ACCOUNT_EXISTS)
        ) as refused:
            await store.create_account(duplicate, NOW)
        assert refused.value.code is ErrorCode.ACCOUNT_EXISTS


async def test_a_sign_in_binds_the_google_subject_and_admin_is_a_flag(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(RANI, NOW)

    signed_in = await store.record_sign_in("rani", "google-123", LATER)
    promoted = await store.set_admin("rani", is_admin=True)

    assert (signed_in.google_subject, signed_in.last_login_at) == ("google-123", LATER)
    assert await store.account_by_subject("google-123") == promoted
    assert promoted.is_admin is True
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.ACCOUNT_UNKNOWN)) as refused:
        await store.set_admin("nobody", is_admin=True)
    assert refused.value.code is ErrorCode.ACCOUNT_UNKNOWN


async def test_an_account_owns_many_twins_and_retires_only_its_own(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(RANI, NOW)
    await store.create_account(ADI, NOW)
    await store.create_twin("rani", "rani-eng", "Rani engineering", NOW)
    await store.create_twin("rani", "rani-ops", "Rani ops", LATER)
    await store.create_twin("adi", "adi-main", "Adi", NOW)

    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.TWIN_UNKNOWN)) as foreign:
        await store.retire_twin("adi", "rani-eng", LATER)
    retired = await store.retire_twin("rani", "rani-eng", LATER)

    assert foreign.value.code is ErrorCode.TWIN_UNKNOWN
    assert retired.retired_at == LATER
    assert [twin.twin_id for twin in await store.twins("rani")] == ["rani-ops"]
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.TWIN_EXISTS)) as taken:
        await store.create_twin("adi", "rani-ops", "Taken", NOW)
    assert taken.value.code is ErrorCode.TWIN_EXISTS


async def test_a_personal_token_authenticates_until_revoked_and_is_stored_hashed(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(RANI, NOW)
    await store.create_account(ADI, NOW)

    token, secret = await store.issue_token("rani", "laptop", NOW)
    found = await store.token_account(secret, LATER)
    [listed] = await store.tokens("rani")
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.API_TOKEN_UNKNOWN)) as foreign:
        await store.revoke_token("adi", token.token_id, LATER)
    await store.revoke_token("rani", token.token_id, LATER)

    assert secret.startswith(TOKEN_PREFIX)
    assert found is not None
    assert found.account_id == "rani"
    assert listed.last_used_at == LATER
    assert foreign.value.code is ErrorCode.API_TOKEN_UNKNOWN
    assert await store.token_account(secret, LATER) is None
    assert await store.token_account(secret + "x", NOW) is None


async def test_a_web_session_expires_and_can_be_revoked(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(RANI, NOW)

    secret = await store.open_session("rani", NOW, timedelta(hours=2))
    other = await store.open_session("rani", NOW, timedelta(hours=2))
    await store.revoke_session(other, LATER)

    current = await store.session_account(secret, LATER)
    assert current is not None
    assert current.account_id == "rani"
    assert await store.session_account(secret, NOW + timedelta(hours=3)) is None
    assert await store.session_account(other, LATER) is None


async def test_a_bound_account_refuses_a_different_google_identity(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(RANI, NOW)
    await store.create_account(ADI, NOW)
    await store.record_sign_in("rani", "google-rani", NOW)
    await store.record_sign_in("adi", "google-adi", NOW)

    again = await store.record_sign_in("rani", "google-rani", LATER)
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.ACCOUNT_SUBJECT_MISMATCH)):
        await store.record_sign_in("rani", "google-attacker", LATER)
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.ACCOUNT_SUBJECT_MISMATCH)):
        await store.record_sign_in("rani", "google-adi", LATER)

    assert again.last_login_at == LATER
    current = await store.account("rani")
    assert current is not None
    assert current.google_subject == "google-rani"


async def test_twins_tokens_and_sessions_for_an_unknown_account_are_refused_as_unknown(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)

    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.ACCOUNT_UNKNOWN)):
        await store.create_twin("nobody", "ghost-twin", "Ghost", NOW)
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.ACCOUNT_UNKNOWN)):
        await store.issue_token("nobody", "laptop", NOW)
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.ACCOUNT_UNKNOWN)):
        await store.open_session("nobody", NOW, timedelta(hours=1))


@pytest.mark.parametrize(
    ("email", "name"),
    [("", "Rani"), ("   ", "Rani"), ("not-an-address", "Rani"), ("rani@example.com", "  ")],
)
def test_account_details_are_validated(email: str, name: str) -> None:
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.ACCOUNT_INVALID)):
        NewAccount("rani", email, name)


async def test_a_padded_email_is_the_same_address(migrated_async_engine: AsyncEngine) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(NewAccount("rani", " Rani@Example.com ", " Rani "), NOW)

    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.ACCOUNT_EXISTS)):
        await store.create_account(NewAccount("other", "rani@example.com", "Other"), NOW)
    found = await store.account_by_email(" RANI@example.com")
    assert found is not None
    assert found.display_name == "Rani"


async def test_an_invite_code_finds_its_account_until_it_expires_or_is_used(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    invited, secret = await store.invite_account(RANI, NOW, timedelta(days=7))

    found = await store.invited_account(secret, LATER)
    expired = await store.invited_account(secret, NOW + timedelta(days=8))
    forged = await store.invited_account("fyi_forged", LATER)
    await store.record_sign_in("rani", "google-123", LATER)
    spent = await store.invited_account(secret, LATER)

    assert secret.startswith("fyi_")
    assert found == invited
    assert (expired, forged, spent) == (None, None, None)


async def test_revoking_credentials_ends_every_token_and_session_of_one_account(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(RANI, NOW)
    await store.create_account(ADI, NOW)
    _token, rani_token = await store.issue_token("rani", "cli", NOW)
    rani_session = await store.open_session("rani", NOW, timedelta(days=1))
    _other, adi_token = await store.issue_token("adi", "cli", NOW)

    await store.revoke_credentials("rani", LATER)

    assert await store.token_account(rani_token, LATER) is None
    assert await store.session_account(rani_session, LATER) is None
    adi = await store.token_account(adi_token, LATER)
    assert adi is not None
    assert adi.account_id == "adi"


async def test_the_last_admin_cannot_lose_the_flag(migrated_async_engine: AsyncEngine) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(NewAccount("rani", "rani@example.com", "Rani", is_admin=True), NOW)
    await store.create_account(ADI, NOW)

    with pytest.raises(FakeYouError, match="the last admin keeps the flag"):
        await store.set_admin("rani", is_admin=False)
    await store.set_admin("adi", is_admin=True)
    demoted = await store.set_admin("rani", is_admin=False)
    plain = await store.set_admin("rani", is_admin=False)

    assert (demoted.is_admin, plain.is_admin) == (False, False)


async def test_a_join_profile_round_trips_and_needs_an_active_owned_twin(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(RANI, NOW)
    await store.create_account(ADI, NOW)
    await store.create_twin("rani", "rani_twin", "Rani Twin", NOW)

    saved = await store.set_join_profile("rani", "rani_twin", {"audio": True})
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.TWIN_UNKNOWN)):
        await store.set_join_profile("adi", "rani_twin", {"audio": False})
    await store.retire_twin("rani", "rani_twin", LATER)
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.TWIN_UNKNOWN)):
        await store.set_join_profile("rani", "rani_twin", None)

    assert saved.join_profile == {"audio": True}
    retired = await store.twin("rani_twin")
    assert retired is not None
    assert retired.join_profile == {"audio": True}


async def test_retiring_a_twin_stops_only_its_running_sessions_in_postgresql(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    sessions = SessionStatusStore(migrated_async_engine)
    await store.create_account(RANI, NOW)
    await store.create_twin("rani", "rani-eng", "Rani engineering", NOW)
    await store.create_twin("rani", "rani-ops", "Rani ops", NOW)
    for meeting_id, twin_id in (("eng-live", "rani-eng"), ("eng-done", "rani-eng")):
        await sessions.create(meeting_id, "rani", NOW, payload={"twin_id": twin_id})
        await sessions.join_within(meeting_id, "rani", None, NOW)
    await sessions.create("ops-live", "rani", NOW, payload={"twin_id": "rani-ops"})
    await sessions.join_within("ops-live", "rani", None, NOW)
    await sessions.create("eng-later", "rani", NOW, payload={"twin_id": "rani-eng"})
    await sessions.record_phase(
        "eng-done", PhaseUpdate("ended", NOW, terminal_reason="ended_by_host")
    )

    await store.retire_twin("rani", "rani-eng", LATER)
    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.TWIN_UNKNOWN)) as refused:
        await sessions.join_within("eng-later", "rani", None, LATER)

    desired = {
        meeting_id: status.desired_state if status is not None else None
        for meeting_id in ("eng-live", "eng-done", "ops-live", "eng-later")
        for status in [await sessions.get(meeting_id)]
    }
    assert desired == {
        "eng-live": "stopped",
        "eng-done": "joined",
        "ops-live": "joined",
        "eng-later": "stopped",
    }
    assert refused.value.code is ErrorCode.TWIN_UNKNOWN


async def test_a_join_racing_a_retire_never_leaves_the_twin_in_a_meeting_in_postgresql(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    sessions = SessionStatusStore(migrated_async_engine)
    await store.create_account(RANI, NOW)
    twin_ids = [f"race-{index}" for index in range(8)]
    for twin_id in twin_ids:
        await store.create_twin("rani", twin_id, twin_id, NOW)
        await sessions.create(f"m-{twin_id}", "rani", NOW, payload={"twin_id": twin_id})

    async def join(twin_id: str) -> str:
        try:
            await sessions.join_within(f"m-{twin_id}", "rani", None, LATER)
        except FakeYouError as refused:
            return str(refused.code)
        return "joined"

    async with asyncio.TaskGroup() as group:
        joins = [group.create_task(join(twin_id)) for twin_id in twin_ids]
        for twin_id in twin_ids:
            group.create_task(store.retire_twin("rani", twin_id, LATER))
    outcomes = [task.result() for task in joins]

    assert set(outcomes) <= {"joined", "twin.unknown"}
    states = [await sessions.get(f"m-{twin_id}") for twin_id in twin_ids]
    assert all(state is not None and state.desired_state == "stopped" for state in states)


async def _advisory_waiters(engine: AsyncEngine) -> int:
    async with engine.connect() as connection:
        return (
            await connection.execute(
                text("SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted")
            )
        ).scalar_one()


async def test_new_credentials_wait_for_a_revoke_everything_in_postgresql(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(RANI, NOW)
    _, secret = await store.issue_token("rani", "laptop", NOW)
    session = await store.open_session("rani", NOW, timedelta(hours=1))

    async with migrated_async_engine.begin() as connection:
        await connection.execute(owner_lock("rani"))
        revoke = asyncio.create_task(store.revoke_credentials("rani", LATER))
        issue = asyncio.create_task(store.issue_token("rani", "racing", LATER))
        opening = asyncio.create_task(store.open_session("rani", LATER, timedelta(hours=1)))
        connecting = asyncio.create_task(
            store.connect_calendar("rani", b"sealed", "calendar.readonly", LATER)
        )
        forgetting = asyncio.create_task(store.forget_calendar("rani"))
        tasks = (revoke, issue, opening, connecting, forgetting)
        try:
            for _attempt in range(100):
                if await _advisory_waiters(migrated_async_engine) >= len(tasks):
                    break
                await asyncio.sleep(0.05)
            waiting = tuple(task.done() for task in tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            raise

    try:
        _, raced_secret = await issue
        raced_session = await opening
        await revoke
        await connecting
        await forgetting
    finally:
        for task in tasks:
            task.cancel()
    await store.revoke_credentials("rani", LATER)

    assert waiting == (False, False, False, False, False)
    assert await store.token_account(secret, LATER) is None
    assert await store.token_account(raced_secret, LATER) is None
    assert await store.session_account(session, LATER) is None
    assert await store.session_account(raced_session, LATER) is None
    assert await store.calendar("rani") is None


async def test_a_revoked_credential_cannot_mint_a_replacement_token(
    migrated_async_engine: AsyncEngine,
) -> None:
    store = AccountStore(migrated_async_engine)
    await store.create_account(RANI, NOW)
    _, leaked = await store.issue_token("rani", "laptop", NOW)
    session = await store.open_session("rani", NOW, timedelta(hours=1))

    await store.issue_token("rani", "second", NOW, authorized_by=secret_digest(leaked))
    await store.issue_token("rani", "third", NOW, authorized_by=secret_digest(session))
    await store.revoke_credentials("rani", LATER)

    for credential in (secret_digest(leaked), secret_digest(session)):
        with pytest.raises(
            FakeYouError, match=message_pattern(ErrorCode.API_UNAUTHORIZED)
        ) as refused:
            await store.issue_token("rani", "replacement", LATER, authorized_by=credential)
        assert refused.value.code is ErrorCode.API_UNAUTHORIZED
    await store.issue_token("rani", "operator", LATER)

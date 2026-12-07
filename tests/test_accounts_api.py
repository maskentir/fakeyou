from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest

from fakeyou.api.owner_model import owner_model
from fakeyou.api.schemas import JoinProfile
from fakeyou.config.settings import Settings
from fakeyou.db.owner_model import OwnerModelSnapshot, TwinScope
from tests.test_api_sessions import ACCOUNTS_AT, SESSION_PAYLOAD, ApiHarness

AT = datetime.now(UTC)


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[ApiHarness]:
    settings.speech.language = SESSION_PAYLOAD["persona"]["language"]
    harness = ApiHarness(settings)
    try:
        yield harness
    finally:
        await harness.aclose()


async def test_me_shows_the_account_and_its_active_twins(api: ApiHarness) -> None:
    await api.accounts.retire_twin("demo_owner", "other_twin", ACCOUNTS_AT)

    response = await api.get("/v1/me")

    body = response.json()
    assert response.status_code == 200
    assert (body["account"]["account_id"], body["account"]["is_admin"]) == ("demo_owner", False)
    assert [twin["twin_id"] for twin in body["twins"]] == ["demo_twin"]
    assert "google_subject" not in body["account"]
    assert body["meeting_language"] == api.settings.speech.language


async def test_usage_shows_todays_spending_against_the_daily_limits(api: ApiHarness) -> None:
    today = datetime.now(UTC).date()
    await api.accounts.spend_allowance("demo_owner", "meeting", today, 99)
    await api.accounts.spend_allowance("demo_owner", "meeting", today, 99)
    await api.accounts.spend_allowance("demo_owner", "debrief", today, 99)

    response = await api.get("/v1/me/usage")
    admin = await api.get("/v1/me/usage", principal="admin")

    body = response.json()
    assert response.status_code == 200
    assert body["day"] == today.isoformat()
    assert body["limited"] is True
    items = {item["kind"]: item for item in body["items"]}
    assert items["meeting"] == {
        "kind": "meeting",
        "used": 2,
        "limit": api.settings.limits.meetings_per_day,
    }
    assert items["debrief"]["used"] == 1
    assert items["answer"]["used"] == 0
    assert set(items) == {"meeting", "debrief", "answer", "lineage", "ingestion", "reembed"}
    assert admin.json()["limited"] is False


async def test_an_owner_creates_lists_and_retires_twins(api: ApiHarness) -> None:
    created = await api.post("/v1/twins", json={"display_name": "Sales Twin"})
    twin_id = created.json()["twin_id"]

    listed = await api.get("/v1/twins")
    retired = await api.delete(f"/v1/twins/{twin_id}")
    again = await api.delete(f"/v1/twins/{twin_id}")
    after = await api.get("/v1/twins")

    assert created.status_code == 201
    assert twin_id.startswith("twin_")
    assert twin_id in [twin["twin_id"] for twin in listed.json()]
    assert retired.status_code == 200
    assert again.json()["error"]["code"] == "twin.unknown"
    assert twin_id not in [twin["twin_id"] for twin in after.json()]


async def test_another_accounts_twin_cannot_be_retired(api: ApiHarness) -> None:
    response = await api.delete("/v1/twins/rival_twin")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "twin.unknown"
    rival = await api.accounts.twin("rival_twin")
    assert rival is not None
    assert rival.retired_at is None


ITEM = {"kind": "fact", "topic": "vendor", "statement": "Orchid hosts us."}


@pytest.mark.parametrize("twin_id", ["rival_twin", "missing_twin"])
async def test_the_owner_model_answers_only_for_an_owned_twin(
    api: ApiHarness, twin_id: str
) -> None:
    read = await api.get(f"/v1/twins/{twin_id}/owner-model")
    write = await api.post(f"/v1/twins/{twin_id}/owner-model", json=ITEM)

    assert [read.json()["error"]["code"], write.json()["error"]["code"]] == [
        "twin.unknown",
        "twin.unknown",
    ]


class ForgettingOwnerModel:
    def __init__(self) -> None:
        self.forgotten: list[tuple[TwinScope, str]] = []

    async def snapshot(self, scope: TwinScope, version: int | None = None) -> OwnerModelSnapshot:
        del scope, version
        return OwnerModelSnapshot(version=0, items=())

    async def forget(self, scope: TwinScope, item_id: str, at: datetime) -> None:
        del at
        self.forgotten.append((scope, item_id))


async def test_a_retired_twin_keeps_its_owner_model_readable_and_erasable(
    api: ApiHarness,
) -> None:
    owner_model_store = ForgettingOwnerModel()
    api.app.dependency_overrides[owner_model] = lambda: owner_model_store
    await api.delete("/v1/twins/demo_twin")

    read = await api.get("/v1/twins/demo_twin/owner-model")
    write = await api.post("/v1/twins/demo_twin/owner-model", json=ITEM)
    forgotten = await api.delete("/v1/twins/demo_twin/owner-model/items/item-1")

    assert read.status_code == 200
    assert write.json()["error"]["code"] == "twin.unknown"
    assert forgotten.status_code == 204
    assert owner_model_store.forgotten == [(TwinScope("demo_owner", "demo_twin"), "item-1")]


async def test_a_session_of_a_retired_twin_cannot_join(api: ApiHarness) -> None:
    created = await api.post("/v1/sessions", json=SESSION_PAYLOAD)
    await api.delete("/v1/twins/demo_twin")

    response = await api.post(f"/v1/sessions/{created.json()['meeting_id']}/join")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "twin.unknown"


async def test_retiring_a_twin_stops_the_meeting_it_is_in(api: ApiHarness) -> None:
    created = await api.post("/v1/sessions", json=SESSION_PAYLOAD)
    meeting_id = created.json()["meeting_id"]
    await api.post(f"/v1/sessions/{meeting_id}/join")

    retired = await api.delete("/v1/twins/demo_twin")
    status = await api.get(f"/v1/sessions/{meeting_id}")

    assert retired.status_code == 200
    assert status.json()["desired_state"] == "stopped"


async def test_a_personal_token_is_shown_once_and_can_be_revoked(api: ApiHarness) -> None:
    issued = await api.post("/v1/tokens", json={"name": "laptop"})
    secret = issued.json()["secret"]
    token_id = issued.json()["token"]["token_id"]
    bearer = {"Authorization": f"Bearer {secret}"}

    signed_in = await api.get("/v1/me", headers=bearer)
    listed = await api.get("/v1/tokens")
    revoked = await api.delete(f"/v1/tokens/{token_id}")
    after = await api.get("/v1/me", headers=bearer)

    assert issued.status_code == 201
    assert secret.startswith("fyt_")
    assert signed_in.json()["account"]["account_id"] == "demo_owner"
    assert secret not in listed.text
    assert "laptop" in [token["name"] for token in listed.json()]
    assert revoked.json()["revoked_at"] is not None
    assert after.status_code == 401


async def test_another_accounts_token_cannot_be_revoked(api: ApiHarness) -> None:
    [admin_token] = await api.accounts.tokens("demo_admin")

    response = await api.delete(f"/v1/tokens/{admin_token.token_id}")

    assert response.json()["error"]["code"] == "api_token.unknown"
    assert (await api.get("/v1/me", principal="admin")).status_code == 200


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("get", "/v1/admin/accounts", None),
        ("post", "/v1/admin/accounts", {"email": "new@example.com", "display_name": "New"}),
        ("put", "/v1/admin/accounts/demo_owner/admin", {"is_admin": True}),
    ],
)
async def test_account_administration_needs_the_admin_flag(
    api: ApiHarness, method: str, path: str, body: object
) -> None:
    response = await api.client.request(
        method.upper(), path, json=body, headers={"Authorization": "Bearer owner-secret"}
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "api.forbidden"


async def test_an_admin_invites_with_a_one_time_link_and_promotes(api: ApiHarness) -> None:
    invited = await api.post(
        "/v1/admin/accounts",
        principal="admin",
        json={"email": "Partner@Example.com", "display_name": "Partner"},
    )
    body = invited.json()
    account_id = body["account"]["account_id"]
    promoted = await api.put(
        f"/v1/admin/accounts/{account_id}/admin", principal="admin", json={"is_admin": True}
    )
    listed = await api.get("/v1/admin/accounts", principal="admin")

    assert invited.status_code == 201
    assert body["account"]["email"] == "partner@example.com"
    assert (body["account"]["is_admin"], body["account"]["signed_in"]) == (False, False)
    assert body["invite_url"].startswith(f"{api.base_url}/v1/auth/google/start?invite=fyi_")
    assert promoted.json()["is_admin"] is True
    assert account_id in [account["account_id"] for account in listed.json()]
    assert "fyi_" not in listed.text


async def test_the_last_admin_keeps_the_flag(api: ApiHarness) -> None:
    alone = await api.put(
        "/v1/admin/accounts/demo_admin/admin", principal="admin", json={"is_admin": False}
    )
    await api.accounts.set_admin("demo_owner", is_admin=True)
    handed_over = await api.put(
        "/v1/admin/accounts/demo_admin/admin", principal="admin", json={"is_admin": False}
    )

    assert alone.status_code == 400
    assert handed_over.json()["is_admin"] is False


async def test_revoking_every_credential_locks_out_each_token_and_session(
    api: ApiHarness,
) -> None:
    minted = (await api.post("/v1/tokens", json={"name": "leaked"})).json()["secret"]
    session = await api.accounts.open_session("demo_owner", AT, timedelta(days=1))

    response = await api.delete("/v1/me/credentials")

    assert response.status_code == 204
    assert (await api.get("/v1/me")).status_code == 401
    assert (
        await api.get("/v1/me", headers={"Authorization": f"Bearer {minted}"})
    ).status_code == 401
    assert await api.accounts.session_account(session, AT) is None
    assert (await api.get("/v1/me", principal="admin")).status_code == 200


PROFILE = {"persona": SESSION_PAYLOAD["persona"], "audio": True, "conversation": False}


async def test_a_twin_keeps_a_join_profile_that_starts_its_sessions(api: ApiHarness) -> None:
    missing = await api.get("/v1/twins/demo_twin/join-profile")
    saved = await api.put("/v1/twins/demo_twin/join-profile", json=PROFILE)
    read = await api.get("/v1/twins/demo_twin/join-profile")
    request = JoinProfile.model_validate(read.json()).request_for(
        link="https://meet.google.com/abc-defg-hij",
        meeting_id="from-profile",
        owner_id="demo_owner",
        twin_id="demo_twin",
    )
    started = await api.post("/v1/sessions", json=request.model_dump(mode="json"))

    assert missing.json()["error"]["code"] == "twin.join_profile_missing"
    assert saved.status_code == 200
    assert read.json()["persona"]["twin_id"] == "demo_twin"
    assert started.status_code == 201
    assert started.json()["meeting_id"] == "from-profile"


@pytest.mark.parametrize(
    ("twin_id", "profile", "status", "code"),
    [
        ("other_twin", PROFILE, 400, "persona.identity_mismatch"),
        (
            "demo_twin",
            {**PROFILE, "audio": False, "conversation": True},
            400,
            "meeting.converse_requires_audio",
        ),
        ("demo_twin", {**PROFILE, "duration": 999_999}, 429, "account.limit_reached"),
        ("rival_twin", PROFILE, 404, "twin.unknown"),
    ],
    ids=["persona-of-another-twin", "conversation-without-audio", "over-duration", "foreign"],
)
async def test_a_join_profile_is_checked_like_a_session_request(
    api: ApiHarness, twin_id: str, profile: dict[str, object], status: int, code: str
) -> None:
    response = await api.put(f"/v1/twins/{twin_id}/join-profile", json=profile)

    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    twin = await api.accounts.twin(twin_id)
    assert twin is not None
    assert twin.join_profile is None


async def test_a_join_profile_in_another_language_than_the_meetings_is_refused(
    api: ApiHarness,
) -> None:
    other = "id" if api.settings.speech.language == "en" else "en"
    persona = {**PROFILE["persona"], "language": other}

    response = await api.put(
        "/v1/twins/demo_twin/join-profile", json={**PROFILE, "persona": persona}
    )

    assert response.json()["error"]["code"] == "meeting.persona_language_mismatch"
    twin = await api.accounts.twin("demo_twin")
    assert twin is not None
    assert twin.join_profile is None


async def test_a_retired_twin_shows_its_profile_but_takes_no_changes(api: ApiHarness) -> None:
    await api.put("/v1/twins/demo_twin/join-profile", json=PROFILE)
    await api.delete("/v1/twins/demo_twin")

    read = await api.get("/v1/twins/demo_twin/join-profile")
    saved = await api.put("/v1/twins/demo_twin/join-profile", json=PROFILE)
    dropped = await api.delete("/v1/twins/demo_twin/join-profile")

    assert read.status_code == 200
    assert [saved.json()["error"]["code"], dropped.json()["error"]["code"]] == [
        "twin.unknown",
        "twin.unknown",
    ]


async def test_a_profile_saved_by_an_older_version_reads_as_stale(api: ApiHarness) -> None:
    await api.accounts.set_join_profile("demo_owner", "demo_twin", {"retired_field": True})

    response = await api.get("/v1/twins/demo_twin/join-profile")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "twin.join_profile_stale"


async def test_dropping_a_join_profile_forgets_it(api: ApiHarness) -> None:
    await api.put("/v1/twins/demo_twin/join-profile", json=PROFILE)

    dropped = await api.delete("/v1/twins/demo_twin/join-profile")

    assert dropped.status_code == 204
    assert (await api.get("/v1/twins/demo_twin/join-profile")).status_code == 404

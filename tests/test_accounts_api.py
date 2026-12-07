from collections.abc import AsyncIterator

import pytest

from fakeyou.config.settings import Settings
from tests.test_api_sessions import ACCOUNTS_AT, ApiHarness


@pytest.fixture
async def api(settings: Settings) -> AsyncIterator[ApiHarness]:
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


@pytest.mark.parametrize("twin_id", ["rival_twin", "retired_twin", "missing_twin"])
async def test_the_owner_model_answers_only_for_an_owned_active_twin(
    api: ApiHarness, twin_id: str
) -> None:
    api.accounts.seed_twin("demo_owner", "retired_twin", ACCOUNTS_AT)
    await api.accounts.retire_twin("demo_owner", "retired_twin", ACCOUNTS_AT)

    read = await api.get(f"/v1/twins/{twin_id}/owner-model")
    write = await api.post(
        f"/v1/twins/{twin_id}/owner-model",
        json={"kind": "fact", "topic": "vendor", "statement": "Orchid hosts us."},
    )

    assert (read.status_code, write.status_code) == (404, 404)
    assert write.json()["error"]["code"] == "twin.unknown"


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


async def test_an_admin_invites_lists_and_promotes_accounts(api: ApiHarness) -> None:
    invited = await api.post(
        "/v1/admin/accounts",
        principal="admin",
        json={"email": "Partner@Example.com", "display_name": "Partner"},
    )
    account_id = invited.json()["account_id"]
    promoted = await api.put(
        f"/v1/admin/accounts/{account_id}/admin", principal="admin", json={"is_admin": True}
    )
    listed = await api.get("/v1/admin/accounts", principal="admin")

    assert invited.status_code == 201
    assert (invited.json()["email"], invited.json()["is_admin"]) == ("partner@example.com", False)
    assert promoted.json()["is_admin"] is True
    assert account_id in [account["account_id"] for account in listed.json()]


async def test_an_admin_cannot_drop_their_own_flag(api: ApiHarness) -> None:
    response = await api.put(
        "/v1/admin/accounts/demo_admin/admin", principal="admin", json={"is_admin": False}
    )

    assert response.status_code == 400
    admin = await api.accounts.account("demo_admin")
    assert admin is not None
    assert admin.is_admin is True

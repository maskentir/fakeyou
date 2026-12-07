from collections.abc import AsyncIterator
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from authlib.integrations.starlette_client import StarletteOAuth2App
from fastapi import Request, Response
from pydantic import SecretStr

from fakeyou.api.app import ApiDeps, create_app
from fakeyou.api.auth import SESSION_COOKIE, account_store
from fakeyou.api.sign_in import SIGN_IN_COOKIE, GoogleIdentity, signed_in_account
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import Settings
from fakeyou.db.accounts import NewAccount
from tests._account_fakes import SEEDED_AT, MemoryAccounts
from tests._error_support import message_pattern

AT = datetime(2026, 12, 7, 9, tzinfo=UTC)
WEB_ORIGIN = "http://127.0.0.1:8000"
RANI = GoogleIdentity(
    subject="google-rani", email="Rani@Example.com", email_verified=True, name="Rani"
)
GOOGLE_METADATA = {
    "issuer": "https://accounts.google.com",
    "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
    "token_endpoint": "https://oauth2.googleapis.com/token",
    "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
}


class FakeGoogle:
    def __init__(self, identity: GoogleIdentity) -> None:
        self.identity_to_return = identity

    async def redirect(self, request: Request) -> Response:
        del request
        return Response(status_code=302, headers={"location": "https://accounts.google.com/"})

    async def identity(self, request: Request) -> GoogleIdentity:
        del request
        return self.identity_to_return


async def test_a_first_sign_in_creates_an_account_with_one_twin() -> None:
    accounts = MemoryAccounts()

    account = await signed_in_account(accounts, RANI, AT)
    again = await signed_in_account(accounts, RANI, AT)

    assert (account.email, account.display_name, account.google_subject) == (
        "rani@example.com",
        "Rani",
        "google-rani",
    )
    assert again.account_id == account.account_id
    assert [twin.display_name for twin in await accounts.twins(account.account_id)] == ["Rani"]
    assert len(await accounts.accounts()) == 1


async def test_a_bootstrapped_account_binds_on_its_first_sign_in() -> None:
    accounts = MemoryAccounts()
    accounts.seed(
        NewAccount("hard_owner", "rani@example.com", "Hard Owner", is_admin=True), SEEDED_AT
    )

    account = await signed_in_account(accounts, RANI, AT)

    assert (account.account_id, account.is_admin, account.google_subject) == (
        "hard_owner",
        True,
        "google-rani",
    )
    assert await accounts.twins("hard_owner") == []


async def test_an_unverified_email_never_signs_in() -> None:
    accounts = MemoryAccounts()
    unverified = RANI.model_copy(update={"email_verified": False})

    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.AUTH_EMAIL_UNVERIFIED)):
        await signed_in_account(accounts, unverified, AT)

    assert await accounts.accounts() == []


async def test_another_google_identity_cannot_take_over_a_bound_email() -> None:
    accounts = MemoryAccounts()
    await signed_in_account(accounts, RANI, AT)
    impostor = RANI.model_copy(update={"subject": "google-impostor"})

    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.ACCOUNT_SUBJECT_MISMATCH)):
        await signed_in_account(accounts, impostor, AT)


@pytest.fixture
async def client(settings: Settings) -> AsyncIterator[tuple[httpx2.AsyncClient, MemoryAccounts]]:
    accounts = MemoryAccounts()
    app = create_app(settings, ApiDeps(test_routes=True))
    app.state.google = FakeGoogle(RANI)
    app.dependency_overrides[account_store] = lambda: accounts
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        yield http, accounts


async def test_the_callback_sets_a_locked_down_session_cookie_and_returns_to_the_web(
    client: tuple[httpx2.AsyncClient, MemoryAccounts],
) -> None:
    http, _accounts = client

    response = await http.get("/v1/auth/google/callback")

    assert response.status_code == 303
    assert response.headers["location"] == WEB_ORIGIN
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{SESSION_COOKIE}=fys_")
    for attribute in ("HttpOnly", "Secure", "SameSite=lax", "Max-Age=1209600"):
        assert attribute in cookie


async def test_a_cookie_session_reads_freely_but_writes_only_from_the_web_origin(
    client: tuple[httpx2.AsyncClient, MemoryAccounts],
) -> None:
    http, _accounts = client
    secret = (await http.get("/v1/auth/google/callback")).cookies[SESSION_COOKIE]
    cookie = {"Cookie": f"{SESSION_COOKIE}={secret}"}

    read = await http.get("/v1/test/owner", headers=cookie)
    forged = await http.post("/v1/auth/logout", headers={**cookie, "Origin": "https://evil.test"})
    missing = await http.post("/v1/auth/logout", headers=cookie)
    logout = await http.post("/v1/auth/logout", headers={**cookie, "Origin": WEB_ORIGIN})
    after = await http.get("/v1/test/owner", headers=cookie)

    assert read.status_code == 200
    assert [forged.json()["error"]["code"], missing.json()["error"]["code"]] == [
        "api.origin_refused",
        "api.origin_refused",
    ]
    assert logout.status_code == 204
    assert f'{SESSION_COOKIE}=""' in logout.headers["set-cookie"]
    assert after.status_code == 401


async def test_a_personal_token_skips_the_origin_check(
    client: tuple[httpx2.AsyncClient, MemoryAccounts],
) -> None:
    http, accounts = client
    account = await signed_in_account(accounts, RANI, AT)
    _token, secret = await accounts.issue_token(account.account_id, "cli", AT)

    response = await http.post("/v1/auth/logout", headers={"Authorization": f"Bearer {secret}"})

    assert response.status_code == 204


async def test_sign_in_answers_disabled_without_a_google_client(settings: Settings) -> None:
    app = create_app(settings)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        response = await http.get("/v1/auth/google/start")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "auth.google_disabled"


def _google_settings(settings: Settings) -> Settings:
    settings.sign_in.google_client_id = "client-1.apps.googleusercontent.com"
    settings.sign_in.google_client_secret = SecretStr("client-secret")
    settings.sign_in.state_secret = SecretStr("state-secret")
    return settings


def test_google_sign_in_refuses_to_start_without_a_state_secret(settings: Settings) -> None:
    _google_settings(settings).sign_in.state_secret = None

    with pytest.raises(FakeYouError, match="FAKEYOU_SIGN_IN__STATE_SECRET"):
        create_app(settings)


@pytest.fixture
def google_metadata(monkeypatch: pytest.MonkeyPatch) -> None:
    async def metadata(_app: StarletteOAuth2App) -> dict[str, Any]:
        return GOOGLE_METADATA

    monkeypatch.setattr(StarletteOAuth2App, "load_server_metadata", metadata)


@pytest.mark.usefixtures("google_metadata")
async def test_start_redirects_to_google_with_state_nonce_and_pkce(settings: Settings) -> None:
    app = create_app(_google_settings(settings))
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        response = await http.get("/v1/auth/google/start")

    target = urlsplit(response.headers["location"])
    query = parse_qs(target.query)
    assert response.status_code == 302
    assert (
        f"{target.scheme}://{target.netloc}{target.path}"
        == (GOOGLE_METADATA["authorization_endpoint"])
    )
    assert query["client_id"] == ["client-1.apps.googleusercontent.com"]
    assert query["redirect_uri"] == ["http://127.0.0.1:8000/v1/auth/google/callback"]
    assert query["scope"] == ["openid email profile"]
    assert query["code_challenge_method"] == ["S256"]
    assert {"state", "nonce", "code_challenge"} <= set(query)
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{SIGN_IN_COOKIE}=")
    for attribute in ("path=/v1/auth/google", "httponly", "secure", "samesite=lax"):
        assert attribute in cookie.lower()


@pytest.mark.usefixtures("google_metadata")
async def test_a_callback_without_the_sign_in_state_is_refused(settings: Settings) -> None:
    app = create_app(_google_settings(settings))
    app.dependency_overrides[account_store] = MemoryAccounts
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        response = await http.get("/v1/auth/google/callback?code=forged&state=forged")

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "auth.google_failed"
    assert SESSION_COOKIE not in response.headers.get("set-cookie", "")

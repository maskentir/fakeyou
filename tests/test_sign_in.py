import time
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast, override
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from authlib.integrations.starlette_client import StarletteOAuth2App
from cryptography.fernet import Fernet
from fastapi import Request, Response
from joserfc import jwt
from joserfc.jwk import KeySet, RSAKey
from pydantic import SecretStr, ValidationError
from sqlalchemy.exc import ProgrammingError

from fakeyou.api.app import ApiDeps, create_app
from fakeyou.api.auth import account_store, session_cookie_name
from fakeyou.api.sign_in import (
    CALENDAR_SCOPE,
    INVITE_COOKIE,
    SIGN_IN_COOKIE,
    GoogleIdentity,
    SignInAttempt,
    signed_in_account,
)
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import Settings, SignInSettings
from fakeyou.db.accounts import Account, AccountStore, NewAccount, OAuthStateRecord
from tests._account_fakes import SEEDED_AT, MemoryAccounts
from tests._error_support import message_pattern

AT = datetime(2026, 12, 7, 9, tzinfo=UTC)
TOKEN_KEY = Fernet.generate_key().decode()
WEB_ORIGIN = "http://127.0.0.1:8000"
CLIENT_ID = "client-1.apps.googleusercontent.com"
RANI = GoogleIdentity(
    subject="google-rani",
    email="Rani@Example.com",
    email_verified=True,
    name="Rani",
    hosted_domain="example.com",
)
SIGNING_KEY = RSAKey.generate_key(2048, parameters={"kid": "google-1"})
GOOGLE_METADATA = {
    "issuer": "https://accounts.google.com",
    "authorization_endpoint": "https://accounts.google.com/o/oauth2/v2/auth",
    "token_endpoint": "https://oauth2.googleapis.com/token",
    "jwks_uri": "https://www.googleapis.com/oauth2/v3/certs",
    "jwks": KeySet([SIGNING_KEY]).as_dict(private=False),
    "id_token_signing_alg_values_supported": ["RS256"],
}


class FakeGoogle:
    def __init__(self, identity: GoogleIdentity) -> None:
        self.identity_to_return = identity

    async def redirect(self, request: Request, *, consent: bool) -> Response:
        del request, consent
        return Response(status_code=302, headers={"location": "https://accounts.google.com/"})

    async def identity(self, request: Request) -> GoogleIdentity:
        del request
        return self.identity_to_return


async def test_a_first_sign_in_creates_an_account_with_one_twin() -> None:
    accounts = MemoryAccounts()

    account = await signed_in_account(accounts, SignInAttempt(RANI, AT), open_sign_up=True)
    again = await signed_in_account(accounts, SignInAttempt(RANI, AT), open_sign_up=True)

    assert (account.email, account.display_name, account.google_subject) == (
        "rani@example.com",
        "Rani",
        "google-rani",
    )
    assert again.account_id == account.account_id
    assert [twin.display_name for twin in await accounts.twins(account.account_id)] == ["Rani"]
    assert len(await accounts.accounts()) == 1


async def test_a_closed_sign_up_refuses_an_unknown_google_account() -> None:
    accounts = MemoryAccounts()

    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.AUTH_SIGN_UP_CLOSED)):
        await signed_in_account(accounts, SignInAttempt(RANI, AT), open_sign_up=False)

    assert await accounts.accounts() == []


class LateAccounts(MemoryAccounts):
    def __init__(self) -> None:
        super().__init__()
        self.stale_reads = 1

    @override
    async def account_by_subject(self, subject: str) -> Account | None:
        if self.stale_reads:
            self.stale_reads -= 1
            return None
        return await super().account_by_subject(subject)

    @override
    async def account_by_email(self, email: str) -> Account | None:
        del email
        return None


async def test_a_concurrent_first_sign_in_lands_on_the_account_that_won() -> None:
    accounts = LateAccounts()
    accounts.stale_reads = 0
    winner = await signed_in_account(accounts, SignInAttempt(RANI, AT), open_sign_up=True)
    accounts.stale_reads = 1

    account = await signed_in_account(accounts, SignInAttempt(RANI, AT), open_sign_up=True)

    assert account.account_id == winner.account_id
    assert len(await accounts.accounts()) == 1


@pytest.mark.parametrize(
    ("email", "hosted_domain"),
    [("rani@gmail.com", None), ("rani@example.com", "example.com")],
    ids=["gmail", "workspace"],
)
async def test_a_bootstrapped_account_binds_when_google_manages_its_email(
    email: str, hosted_domain: str | None
) -> None:
    accounts = MemoryAccounts()
    accounts.seed(NewAccount("hard_owner", email, "Hard Owner", is_admin=True), SEEDED_AT)
    identity = RANI.model_copy(update={"email": email, "hosted_domain": hosted_domain})

    account = await signed_in_account(accounts, SignInAttempt(identity, AT), open_sign_up=False)

    assert (account.account_id, account.is_admin, account.google_subject) == (
        "hard_owner",
        True,
        "google-rani",
    )


async def test_an_email_google_does_not_manage_never_claims_an_admin_account() -> None:
    accounts = MemoryAccounts()
    accounts.seed(
        NewAccount("hard_owner", "rani@example.com", "Hard Owner", is_admin=True), SEEDED_AT
    )
    consumer = RANI.model_copy(update={"hosted_domain": None})

    with pytest.raises(
        FakeYouError, match=message_pattern(ErrorCode.AUTH_EMAIL_NOT_GOOGLE_MANAGED)
    ):
        await signed_in_account(accounts, SignInAttempt(consumer, AT), open_sign_up=True)

    hard_owner = await accounts.account("hard_owner")
    assert hard_owner is not None
    assert hard_owner.google_subject is None


CONSUMER = RANI.model_copy(update={"hosted_domain": None})
INVITE_DAYS = timedelta(days=7)


async def test_an_invite_link_binds_a_google_account_google_does_not_manage() -> None:
    accounts = MemoryAccounts()
    invited, secret = await accounts.invite_account(
        NewAccount("partner", "rani@example.com", "Partner"), SEEDED_AT, INVITE_DAYS
    )

    account = await signed_in_account(
        accounts, SignInAttempt(CONSUMER, SEEDED_AT, secret), open_sign_up=False
    )

    assert (account.account_id, account.google_subject) == (invited.account_id, "google-rani")
    assert await accounts.invited_account(secret, SEEDED_AT) is None


@pytest.mark.parametrize(
    ("invite", "at"),
    [(None, SEEDED_AT), ("fyi_forged", SEEDED_AT), ("real", SEEDED_AT + timedelta(days=8))],
    ids=["no-invite", "forged-invite", "expired-invite"],
)
async def test_an_unproven_claim_on_an_existing_account_is_refused(
    invite: str | None, at: datetime
) -> None:
    accounts = MemoryAccounts()
    _invited, secret = await accounts.invite_account(
        NewAccount("partner", "rani@example.com", "Partner"), SEEDED_AT, INVITE_DAYS
    )
    presented = secret if invite == "real" else invite

    with pytest.raises(
        FakeYouError, match=message_pattern(ErrorCode.AUTH_EMAIL_NOT_GOOGLE_MANAGED)
    ):
        await signed_in_account(accounts, SignInAttempt(CONSUMER, at, presented), open_sign_up=True)


async def test_an_invite_for_another_email_does_not_bind() -> None:
    accounts = MemoryAccounts()
    _invited, secret = await accounts.invite_account(
        NewAccount("partner", "someone@example.com", "Partner"), SEEDED_AT, INVITE_DAYS
    )

    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.AUTH_SIGN_UP_CLOSED)):
        await signed_in_account(
            accounts, SignInAttempt(CONSUMER, SEEDED_AT, secret), open_sign_up=False
        )


async def test_an_account_promoted_after_binding_cannot_sign_in_without_a_managed_email() -> None:
    accounts = MemoryAccounts()
    _invited, secret = await accounts.invite_account(
        NewAccount("partner", "rani@example.com", "Partner"), SEEDED_AT, INVITE_DAYS
    )
    await signed_in_account(
        accounts, SignInAttempt(CONSUMER, SEEDED_AT, secret), open_sign_up=False
    )
    await accounts.set_admin("partner", is_admin=True)

    with pytest.raises(
        FakeYouError, match=message_pattern(ErrorCode.AUTH_EMAIL_NOT_GOOGLE_MANAGED)
    ):
        await signed_in_account(accounts, SignInAttempt(CONSUMER, AT), open_sign_up=False)


async def test_an_unverified_email_never_signs_in() -> None:
    accounts = MemoryAccounts()
    unverified = RANI.model_copy(update={"email_verified": False})

    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.AUTH_EMAIL_UNVERIFIED)):
        await signed_in_account(accounts, SignInAttempt(unverified, AT), open_sign_up=True)

    assert await accounts.accounts() == []


async def test_another_google_identity_cannot_take_over_a_bound_email() -> None:
    accounts = MemoryAccounts()
    await signed_in_account(accounts, SignInAttempt(RANI, AT), open_sign_up=True)
    impostor = RANI.model_copy(update={"subject": "google-impostor"})

    with pytest.raises(FakeYouError, match=message_pattern(ErrorCode.ACCOUNT_SUBJECT_MISMATCH)):
        await signed_in_account(accounts, SignInAttempt(impostor, AT), open_sign_up=True)


@pytest.mark.parametrize(
    ("configured", "origin"),
    [
        ("HTTPS://App.Example.com:443/", "https://app.example.com"),
        ("http://127.0.0.1:8000", "http://127.0.0.1:8000"),
        ("https://app.example.com:8443", "https://app.example.com:8443"),
    ],
)
def test_the_web_origin_is_stored_as_browsers_send_it(configured: str, origin: str) -> None:
    assert SignInSettings(web_origin=configured).web_origin == origin


@pytest.mark.parametrize(
    "configured", ["https://app.example.com/app", "ftp://app.example.com", "http://app.example.com"]
)
def test_a_web_origin_with_a_path_or_an_insecure_scheme_is_refused(configured: str) -> None:
    with pytest.raises(ValidationError, match="web_origin"):
        SignInSettings(web_origin=configured)


@pytest.fixture
async def client(settings: Settings) -> AsyncIterator[tuple[httpx2.AsyncClient, MemoryAccounts]]:
    settings.sign_in.open_sign_up = True
    accounts = MemoryAccounts()
    app = create_app(settings, ApiDeps(test_routes=True))
    app.state.google = FakeGoogle(RANI)
    app.dependency_overrides[account_store] = lambda: accounts
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        yield http, accounts


async def test_the_callback_sets_a_session_cookie_for_the_origin_scheme(
    client: tuple[httpx2.AsyncClient, MemoryAccounts],
) -> None:
    http, _accounts = client

    response = await http.get("/v1/auth/google/callback")

    assert response.status_code == 303
    assert response.headers["location"] == WEB_ORIGIN
    cookie = response.headers.get_list("set-cookie")[0]
    assert cookie.startswith("fakeyou_session=fys_")
    for attribute in ("HttpOnly", "SameSite=lax", "Max-Age=1209600", "Path=/"):
        assert attribute in cookie
    assert "Secure" not in cookie
    assert "Domain" not in cookie


async def test_the_callback_sets_a_host_only_secure_cookie_for_https_origins(
    settings: Settings,
) -> None:
    settings.sign_in.web_origin = "https://testserver"
    settings.sign_in.open_sign_up = True
    accounts = MemoryAccounts()
    app = create_app(settings, ApiDeps(test_routes=True))
    app.state.google = FakeGoogle(RANI)
    app.dependency_overrides[account_store] = lambda: accounts

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        response = await http.get("/v1/auth/google/callback")

    cookie = response.headers.get_list("set-cookie")[0]
    assert cookie.startswith("__Host-fakeyou_session=fys_")
    assert "Secure" in cookie


class _FailingGoogle(FakeGoogle):
    @override
    async def identity(self, request: Request) -> GoogleIdentity:
        raise FakeYouError(ErrorCode.AUTH_GOOGLE_FAILED)


async def test_a_failed_callback_redirects_back_to_the_web_with_an_error(
    settings: Settings,
) -> None:
    settings.sign_in.open_sign_up = True
    accounts = MemoryAccounts()
    app = create_app(settings, ApiDeps(test_routes=True))
    app.state.google = _FailingGoogle(RANI)
    app.dependency_overrides[account_store] = lambda: accounts

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        response = await http.get("/v1/auth/google/callback")

    assert response.status_code == 303
    assert response.headers["location"] == f"{WEB_ORIGIN}/?auth_error=auth.google_failed"


async def test_a_cookie_session_reads_freely_but_writes_only_from_the_web_origin(
    client: tuple[httpx2.AsyncClient, MemoryAccounts],
    settings: Settings,
) -> None:
    http, _accounts = client
    cookie_name = session_cookie_name(settings.sign_in)
    secret = (await http.get("/v1/auth/google/callback")).cookies[cookie_name]
    cookie = {"Cookie": f"{cookie_name}={secret}"}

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
    assert f'{cookie_name}=""' in logout.headers["set-cookie"]
    assert after.status_code == 401


async def test_logout_clears_a_stale_cookie(
    client: tuple[httpx2.AsyncClient, MemoryAccounts],
    settings: Settings,
) -> None:
    http, _accounts = client
    cookie_name = session_cookie_name(settings.sign_in)
    stale = {"Cookie": f"{cookie_name}=fys_expired", "Origin": WEB_ORIGIN}

    response = await http.post("/v1/auth/logout", headers=stale)

    assert response.status_code == 204
    assert f'{cookie_name}=""' in response.headers["set-cookie"]


async def test_a_personal_token_skips_the_origin_check_even_beside_a_cookie(
    client: tuple[httpx2.AsyncClient, MemoryAccounts],
    settings: Settings,
) -> None:
    http, accounts = client
    cookie_name = session_cookie_name(settings.sign_in)
    session = (await http.get("/v1/auth/google/callback")).cookies[cookie_name]
    [account] = await accounts.accounts()
    _token, secret = await accounts.issue_token(account.account_id, "cli", AT)
    headers = {"Authorization": f"Bearer {secret}", "Cookie": f"{cookie_name}={session}"}

    response = await http.post("/v1/sessions", headers=headers, json={})

    assert response.json()["error"]["code"] != "api.origin_refused"


async def test_sign_in_answers_disabled_without_a_google_client(settings: Settings) -> None:
    app = create_app(settings)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        response = await http.get("/v1/auth/google/start")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "auth.google_disabled"


def _google_settings(settings: Settings) -> Settings:
    settings.sign_in.google_client_id = CLIENT_ID
    settings.sign_in.google_client_secret = SecretStr("client-secret")
    settings.sign_in.state_secret = SecretStr("state-secret")
    settings.sign_in.token_key = SecretStr(TOKEN_KEY)
    settings.sign_in.open_sign_up = True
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
    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == ["http://127.0.0.1:8000/v1/auth/google/callback"]
    assert query["scope"] == [f"openid email profile {CALENDAR_SCOPE}"]
    assert (query["access_type"], query["include_granted_scopes"]) == (["offline"], ["true"])
    assert "prompt" not in query
    assert query["code_challenge_method"] == ["S256"]
    assert {"state", "nonce", "code_challenge"} <= set(query)
    cookie = response.headers["set-cookie"]
    assert cookie.startswith(f"{SIGN_IN_COOKIE}=")
    for attribute in ("path=/v1/auth/google", "httponly", "samesite=lax"):
        assert attribute in cookie.lower()
    assert "secure" not in cookie.lower()


def _id_token(issued_nonce: str, **overrides: object) -> str:
    now = int(time.time())
    claims: dict[str, object] = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "google-rani",
        "email": "rani@example.com",
        "email_verified": True,
        "name": "Rani",
        "hd": "example.com",
        "iat": now,
        "exp": now + 600,
        "nonce": issued_nonce,
        **overrides,
    }
    return jwt.encode({"alg": "RS256", "kid": "google-1"}, claims, SIGNING_KEY)


async def _google_round_trip(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, **overrides: object
) -> httpx2.Response:
    return await _google_round_trip_into(MemoryAccounts(), settings, monkeypatch, **overrides)


async def _google_round_trip_into(
    accounts: MemoryAccounts,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    **overrides: object,
) -> httpx2.Response:
    granted = overrides.pop("granted", {})
    app = create_app(_google_settings(settings))
    app.dependency_overrides[account_store] = lambda: accounts
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        started = await http.get("/v1/auth/google/start")
        query = parse_qs(urlsplit(started.headers["location"]).query)
        id_token = _id_token(query["nonce"][0], **overrides)

        async def token_endpoint(_app: StarletteOAuth2App, **_params: object) -> dict[str, str]:
            assert isinstance(granted, dict)
            return {
                "access_token": "access",
                "token_type": "Bearer",
                "id_token": id_token,
                **granted,
            }

        monkeypatch.setattr(StarletteOAuth2App, "fetch_access_token", token_endpoint)
        sign_in_cookie = started.headers["set-cookie"].split(";")[0]
        return await http.get(
            f"/v1/auth/google/callback?code=granted&state={query['state'][0]}",
            headers={"Cookie": sign_in_cookie},
        )


@pytest.mark.usefixtures("google_metadata")
async def test_a_cookieless_callback_signs_in_from_the_server_side_state(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    accounts = MemoryAccounts()
    app = create_app(_google_settings(settings))
    app.state.accounts = cast(AccountStore, accounts)
    app.dependency_overrides[account_store] = lambda: accounts

    async def token_endpoint(_app: StarletteOAuth2App, **_params: object) -> dict[str, str]:
        return {"access_token": "access", "token_type": "Bearer", "id_token": id_token}

    monkeypatch.setattr(StarletteOAuth2App, "fetch_access_token", token_endpoint)
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        started = await http.get("/v1/auth/google/start")
        query = parse_qs(urlsplit(started.headers["location"]).query)
        id_token = _id_token(query["nonce"][0])
        callback_url = f"/v1/auth/google/callback?code=granted&state={query['state'][0]}"
        http.cookies.clear()

        signed_in = await http.get(callback_url)
        http.cookies.clear()
        replayed = await http.get(callback_url)

    assert signed_in.status_code == 303
    assert signed_in.headers["location"] == WEB_ORIGIN
    assert "fakeyou_session=" in signed_in.headers["set-cookie"]
    assert replayed.status_code == 303
    assert replayed.headers["location"] == f"{WEB_ORIGIN}/?auth_error=auth.google_failed"


class _BrokenStore(MemoryAccounts):
    @override
    async def store_oauth_state(
        self, _state: str, _data: dict[str, Any], _invite: str | None, _at: datetime
    ) -> None:
        raise ProgrammingError("INSERT INTO oauth_states", {}, Exception("no such table"))

    @override
    async def pop_oauth_state(
        self, _state: str, _at: datetime, _max_age: timedelta
    ) -> OAuthStateRecord | None:
        raise ProgrammingError("DELETE FROM oauth_states", {}, Exception("no such table"))


@pytest.mark.usefixtures("google_metadata")
async def test_start_survives_a_broken_oauth_state_store(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    accounts = _BrokenStore()
    app = create_app(_google_settings(settings))
    app.state.accounts = cast(AccountStore, accounts)
    app.dependency_overrides[account_store] = lambda: accounts

    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        response = await http.get("/v1/auth/google/start")

    assert response.status_code == 302
    assert response.headers["location"].startswith("https://accounts.google.com/")


@pytest.mark.usefixtures("google_metadata")
async def test_a_cookie_callback_survives_a_broken_oauth_state_store(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = await _google_round_trip_into(_BrokenStore(), settings, monkeypatch)

    assert response.status_code == 303
    assert response.headers["location"] == WEB_ORIGIN


@pytest.mark.usefixtures("google_metadata")
async def test_a_genuine_google_id_token_signs_in(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = await _google_round_trip(settings, monkeypatch)

    assert response.status_code == 303
    assert response.headers["set-cookie"].startswith("fakeyou_session=fys_")


@pytest.mark.usefixtures("google_metadata")
@pytest.mark.parametrize(
    "overrides",
    [
        {"exp": int(time.time()) - 3600, "iat": int(time.time()) - 7200},
        {"aud": "someone-else.apps.googleusercontent.com"},
        {"aud": "someone-else.apps.googleusercontent.com", "azp": CLIENT_ID},
        {"iss": "https://evil.example.com"},
        {"nonce": "replayed"},
    ],
    ids=["expired", "wrong-audience", "wrong-audience-our-azp", "wrong-issuer", "wrong-nonce"],
)
async def test_a_rejected_google_id_token_is_a_sign_in_failure(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, overrides: dict[str, object]
) -> None:
    response = await _google_round_trip(settings, monkeypatch, **overrides)

    assert response.status_code == 303
    assert response.headers["location"] == f"{WEB_ORIGIN}/?auth_error=auth.google_failed"


@pytest.mark.usefixtures("google_metadata")
async def test_a_callback_without_the_sign_in_state_is_refused(settings: Settings) -> None:
    app = create_app(_google_settings(settings))
    app.dependency_overrides[account_store] = MemoryAccounts
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        response = await http.get(
            "/v1/auth/google/callback?error=Your+account+is+locked&state=forged"
        )

    assert response.status_code == 303
    assert response.headers["location"] == f"{WEB_ORIGIN}/?auth_error=auth.google_failed"
    assert session_cookie_name(settings.sign_in) not in response.headers.get("set-cookie", "")


async def test_an_invite_link_carries_its_code_through_google_and_is_spent(
    settings: Settings,
) -> None:
    accounts = MemoryAccounts()
    invited, secret = await accounts.invite_account(
        NewAccount("partner", "rani@example.com", "Partner"), datetime.now(UTC), INVITE_DAYS
    )
    app = create_app(settings)
    app.state.google = FakeGoogle(CONSUMER)
    app.dependency_overrides[account_store] = lambda: accounts
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        started = await http.get(f"/v1/auth/google/start?invite={secret}")
        invite_cookie = started.headers["set-cookie"].split(";")[0]
        callback = await http.get("/v1/auth/google/callback", headers={"Cookie": invite_cookie})

    assert invite_cookie == f"{INVITE_COOKIE}={secret}"
    assert "path=/v1/auth/google" in started.headers["set-cookie"].lower()
    assert callback.status_code == 303
    cookies = callback.headers.get_list("set-cookie")
    assert any(cookie.startswith(f'{INVITE_COOKIE}=""') for cookie in cookies)
    bound = await accounts.account(invited.account_id)
    assert bound is not None
    assert bound.google_subject == "google-rani"


@pytest.mark.usefixtures("google_metadata")
async def test_a_consent_sign_in_asks_google_for_the_consent_screen(settings: Settings) -> None:
    app = create_app(_google_settings(settings))
    async with httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="https://testserver"
    ) as http:
        response = await http.get("/v1/auth/google/start?consent=1")

    assert parse_qs(urlsplit(response.headers["location"]).query)["prompt"] == ["consent"]


@pytest.mark.usefixtures("google_metadata")
async def test_a_sign_in_that_grants_the_calendar_seals_the_refresh_token(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    accounts = MemoryAccounts()
    granted = {"refresh_token": "1//refresh", "scope": f"openid email {CALENDAR_SCOPE}"}

    response = await _google_round_trip_into(accounts, settings, monkeypatch, granted=granted)

    [account] = await accounts.accounts()
    connection = await accounts.calendar(account.account_id)
    assert response.status_code == 303
    assert connection is not None
    assert b"1//refresh" not in connection.refresh_token
    assert Fernet(TOKEN_KEY.encode()).decrypt(connection.refresh_token) == b"1//refresh"


@pytest.mark.usefixtures("google_metadata")
@pytest.mark.parametrize(
    "granted",
    [{"scope": f"openid email {CALENDAR_SCOPE}"}, {"refresh_token": "1//r", "scope": "openid"}],
    ids=["no-refresh-token", "calendar-declined"],
)
async def test_a_sign_in_without_calendar_access_connects_no_calendar(
    settings: Settings, monkeypatch: pytest.MonkeyPatch, granted: dict[str, str]
) -> None:
    accounts = MemoryAccounts()

    response = await _google_round_trip_into(accounts, settings, monkeypatch, granted=granted)

    [account] = await accounts.accounts()
    assert response.status_code == 303
    assert await accounts.calendar(account.account_id) is None


@pytest.mark.parametrize(
    ("key", "message"), [(None, "FAKEYOU_SIGN_IN__TOKEN_KEY"), ("short", "Fernet key")]
)
def test_google_sign_in_needs_a_valid_token_key(
    settings: Settings, key: str | None, message: str
) -> None:
    _google_settings(settings).sign_in.token_key = SecretStr(key) if key else None

    with pytest.raises(FakeYouError, match=message):
        create_app(settings)


@pytest.mark.usefixtures("google_metadata")
async def test_a_new_grant_without_the_calendar_disconnects_it_and_a_quiet_one_keeps_it(
    settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    accounts = MemoryAccounts()
    with_calendar = {"refresh_token": "1//r", "scope": f"openid email {CALENDAR_SCOPE}"}
    await _google_round_trip_into(accounts, settings, monkeypatch, granted=with_calendar)
    [account] = await accounts.accounts()

    await _google_round_trip_into(
        accounts, settings, monkeypatch, granted={"scope": f"openid {CALENDAR_SCOPE}"}
    )
    kept = await accounts.calendar(account.account_id)
    await _google_round_trip_into(
        accounts, settings, monkeypatch, granted={"refresh_token": "1//n", "scope": "openid"}
    )

    assert kept is not None
    assert await accounts.calendar(account.account_id) is None

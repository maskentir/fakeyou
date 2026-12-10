import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Annotated, Protocol, cast
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
from authlib.integrations.starlette_client import OAuth, OAuthError, StarletteOAuth2App
from cryptography.fernet import Fernet, MultiFernet
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import RedirectResponse
from joserfc.errors import JoseError
from pydantic import BaseModel, ConfigDict, SecretStr, ValidationError
from sqlalchemy.exc import SQLAlchemyError

from fakeyou.api.auth import (
    account_store,
    cookie_flags,
    require_web_origin,
    session_cookie_name,
)
from fakeyou.catalog.config import ConfigKey
from fakeyou.catalog.errors import ErrorCode, FakeYouError
from fakeyou.config.settings import Settings, SignInSettings, require_secret
from fakeyou.db.accounts import Account, AccountRepository, NewAccount

GOOGLE_METADATA_URL = "https://accounts.google.com/.well-known/openid-configuration"
SIGN_IN_COOKIE = "fakeyou_sign_in"
INVITE_COOKIE = "fakeyou_invite"
GOOGLE_PATH = "/v1/auth/google"
SIGN_IN_SECONDS = 600
CALENDAR_SCOPE = "https://www.googleapis.com/auth/calendar.readonly"
GOOGLE_SCOPES = f"openid email profile {CALENDAR_SCOPE}"
GOOGLE_REVOKE_URL = "https://oauth2.googleapis.com/revoke"
GOOGLE_REVOKE_SECONDS = 10.0
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")
GOOGLE_MANAGED_DOMAINS = frozenset({"gmail.com", "googlemail.com"})

logger = logging.getLogger(__name__)


class GoogleIdentity(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    subject: str
    email: str
    email_verified: bool
    name: str
    hosted_domain: str | None = None
    refresh_token: SecretStr | None = None
    scopes: str = ""

    @property
    def grants_calendar(self) -> bool:
        return self.refresh_token is not None and CALENDAR_SCOPE in self.scopes.split()

    @property
    def google_manages_email(self) -> bool:
        domain = self.email.rpartition("@")[2].casefold()
        return domain in GOOGLE_MANAGED_DOMAINS or domain == (self.hosted_domain or "").casefold()


class _GoogleClaims(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    sub: str
    email: str
    email_verified: bool = False
    name: str | None = None
    hd: str | None = None


class _GoogleToken(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)

    userinfo: _GoogleClaims
    refresh_token: SecretStr | None = None
    scope: str = ""


class GoogleSignIn(Protocol):
    async def redirect(self, request: Request, *, consent: bool) -> Response: ...

    async def identity(self, request: Request) -> GoogleIdentity: ...


class AuthlibGoogle:
    def __init__(self, sign_in: SignInSettings) -> None:
        self._redirect_url = sign_in.google_redirect_url
        self._claims_options = {
            "iss": {"essential": True, "values": list(GOOGLE_ISSUERS)},
            "aud": {"essential": True, "value": sign_in.google_client_id},
        }
        self._client = cast(
            StarletteOAuth2App,
            OAuth().register(
                "google",
                client_id=sign_in.google_client_id,
                client_secret=require_secret(
                    sign_in.google_client_secret, ConfigKey.SIGN_IN_GOOGLE_CLIENT_SECRET
                ),
                server_metadata_url=GOOGLE_METADATA_URL,
                client_kwargs={"scope": GOOGLE_SCOPES, "code_challenge_method": "S256"},
            ),
        )

    async def redirect(self, request: Request, *, consent: bool) -> Response:
        extra = {"prompt": "consent"} if consent else {}
        response = await self._client.authorize_redirect(
            request,
            self._redirect_url,
            access_type="offline",
            include_granted_scopes="true",
            **extra,
        )
        return cast(Response, response)

    async def identity(self, request: Request) -> GoogleIdentity:
        try:
            token = await self._client.authorize_access_token(
                request, claims_options=self._claims_options
            )
            granted = _GoogleToken.model_validate(token)
        except (OAuthError, JoseError, httpx.HTTPError, ValidationError) as error:
            logger.warning("Google sign-in refused: %s", type(error).__name__)
            raise FakeYouError(ErrorCode.AUTH_GOOGLE_FAILED) from None
        claims = granted.userinfo
        return GoogleIdentity(
            subject=claims.sub,
            email=claims.email,
            email_verified=claims.email_verified,
            name=claims.name or claims.email,
            hosted_domain=claims.hd,
            refresh_token=granted.refresh_token,
            scopes=granted.scope,
        )


def token_cipher(sign_in: SignInSettings) -> MultiFernet:
    keys = require_secret(sign_in.token_key, ConfigKey.SIGN_IN_TOKEN_KEY).split(",")
    try:
        return MultiFernet([Fernet(key.strip()) for key in keys])
    except ValueError:
        raise FakeYouError(
            ErrorCode.INPUT_INVALID,
            reason=f"{ConfigKey.SIGN_IN_TOKEN_KEY} must be a Fernet key",
        ) from None


async def revoke_google_grant(refresh_token: str) -> None:
    try:
        async with httpx.AsyncClient(timeout=GOOGLE_REVOKE_SECONDS) as client:
            await client.post(GOOGLE_REVOKE_URL, data={"token": refresh_token})
    except httpx.HTTPError as error:
        logger.warning("Google grant revocation failed: %s", type(error).__name__)


def google_enabled(sign_in: SignInSettings) -> bool:
    return bool(sign_in.google_client_id)


def google_sign_in(request: Request) -> GoogleSignIn:
    google = cast("GoogleSignIn | None", request.app.state.google)
    if google is None:
        raise FakeYouError(ErrorCode.AUTH_GOOGLE_DISABLED)
    return google


async def _created_account(
    accounts: AccountRepository, identity: GoogleIdentity, at: datetime
) -> Account:
    try:
        return await accounts.create_signed_in_account(
            NewAccount(f"acct_{uuid4().hex[:16]}", identity.email, identity.name),
            subject=identity.subject,
            twin_id=f"twin_{uuid4().hex[:16]}",
            at=at,
        )
    except FakeYouError as error:
        if error.code is not ErrorCode.ACCOUNT_EXISTS:
            raise
        winner = await accounts.account_by_subject(identity.subject)
        if winner is None:
            raise
        return winner


@dataclass(frozen=True, slots=True)
class SignInAttempt:
    identity: GoogleIdentity
    at: datetime
    invite: str | None = None


async def _invited(accounts: AccountRepository, attempt: SignInAttempt) -> Account | None:
    if not attempt.invite:
        return None
    invited = await accounts.invited_account(attempt.invite, attempt.at)
    if invited is None or invited.email != attempt.identity.email.casefold():
        return None
    return invited


async def _known_account(accounts: AccountRepository, attempt: SignInAttempt) -> Account | None:
    identity = attempt.identity
    account = await accounts.account_by_subject(identity.subject)
    if account is None:
        account = await _invited(accounts, attempt)
    if account is None:
        account = await accounts.account_by_email(identity.email)
        if account is not None and not identity.google_manages_email:
            raise FakeYouError(ErrorCode.AUTH_EMAIL_NOT_GOOGLE_MANAGED)
    return account


async def signed_in_account(
    accounts: AccountRepository, attempt: SignInAttempt, *, open_sign_up: bool
) -> Account:
    identity = attempt.identity
    if not identity.email_verified:
        raise FakeYouError(ErrorCode.AUTH_EMAIL_UNVERIFIED)
    account = await _known_account(accounts, attempt)
    if account is None:
        if not open_sign_up:
            raise FakeYouError(ErrorCode.AUTH_SIGN_UP_CLOSED)
        account = await _created_account(accounts, identity, attempt.at)
    signed = await accounts.record_sign_in(account.account_id, identity.subject, attempt.at)
    if signed.is_admin and not identity.google_manages_email:
        raise FakeYouError(ErrorCode.AUTH_EMAIL_NOT_GOOGLE_MANAGED)
    return signed


router = APIRouter(prefix="/v1/auth", tags=["auth"])

_Accounts = Annotated[AccountRepository, Depends(account_store)]
_Google = Annotated[GoogleSignIn, Depends(google_sign_in)]


def _sign_in(request: Request) -> SignInSettings:
    return cast(Settings, request.app.state.settings).sign_in


@router.get("/google/start")
async def google_start(
    request: Request,
    *,
    google: _Google,
    invite: Annotated[str | None, Query()] = None,
    consent: Annotated[bool, Query()] = False,
) -> Response:
    response = await google.redirect(request, consent=consent)
    await _store_oauth_state(request, response, invite)
    if invite:
        response.set_cookie(
            INVITE_COOKIE,
            invite,
            max_age=SIGN_IN_SECONDS,
            path=GOOGLE_PATH,
            **cookie_flags(_sign_in(request)),
        )
    return response


async def _store_oauth_state(request: Request, response: Response, invite: str | None) -> None:
    accounts = cast("AccountRepository | None", request.app.state.accounts)
    if accounts is None:
        return
    location = response.headers.get("location", "")
    state = parse_qs(urlsplit(location).query).get("state", [None])[0]
    session = request.scope.get("session")
    if not state or not isinstance(session, dict):
        return
    entry = session.get(f"_state_google_{state}")
    if not isinstance(entry, dict) or not isinstance(entry.get("data"), dict):
        return
    try:
        await accounts.store_oauth_state(state, entry["data"], invite, datetime.now(UTC))
    except (FakeYouError, SQLAlchemyError) as error:
        logger.warning("OAuth state could not be stored: %s", type(error).__name__)


@router.get("/google/callback")
async def google_callback(request: Request, google: _Google, accounts: _Accounts) -> Response:
    sign_in = _sign_in(request)
    try:
        invite = await _pop_oauth_state(request, accounts)
        return await _google_callback(request, google, accounts, sign_in, invite)
    except FakeYouError as error:
        logger.warning("Google callback refused: %s", error.code.value)
        response = RedirectResponse(
            f"{sign_in.web_origin}/?auth_error={error.code.value}", status_code=303
        )
        response.delete_cookie(INVITE_COOKIE, path=GOOGLE_PATH, **cookie_flags(sign_in))
        return response


async def _pop_oauth_state(request: Request, accounts: AccountRepository) -> str | None:
    state = request.query_params.get("state")
    if not state:
        return request.cookies.get(INVITE_COOKIE)
    try:
        record = await accounts.pop_oauth_state(
            state, datetime.now(UTC), timedelta(seconds=SIGN_IN_SECONDS)
        )
    except (FakeYouError, SQLAlchemyError) as error:
        logger.warning("OAuth state could not be loaded: %s", type(error).__name__)
        return request.cookies.get(INVITE_COOKIE)
    if record is None:
        return request.cookies.get(INVITE_COOKIE)
    session = request.scope.setdefault("session", {})
    if isinstance(session, dict):
        session[f"_state_google_{state}"] = {
            "data": record.data,
            "exp": datetime.now(UTC).timestamp() + SIGN_IN_SECONDS,
        }
    return record.invite or request.cookies.get(INVITE_COOKIE)


async def _google_callback(
    request: Request,
    google: GoogleSignIn,
    accounts: AccountRepository,
    sign_in: SignInSettings,
    invite: str | None,
) -> Response:
    now = datetime.now(UTC)
    attempt = SignInAttempt(await google.identity(request), now, invite)
    account = await signed_in_account(accounts, attempt, open_sign_up=sign_in.open_sign_up)
    granted = attempt.identity.refresh_token
    if granted is not None and attempt.identity.grants_calendar:
        cipher: MultiFernet = request.app.state.token_cipher
        sealed = cipher.encrypt(granted.get_secret_value().encode())
        await accounts.connect_calendar(account.account_id, sealed, attempt.identity.scopes, now)
    elif granted is not None:
        await accounts.forget_calendar(account.account_id)
    lifetime = timedelta(days=sign_in.session_days)
    secret = await accounts.open_session(account.account_id, now, lifetime)
    response = RedirectResponse(sign_in.web_origin, status_code=303)
    response.set_cookie(
        session_cookie_name(sign_in),
        secret,
        max_age=int(lifetime.total_seconds()),
        **cookie_flags(sign_in),
    )
    response.delete_cookie(INVITE_COOKIE, path=GOOGLE_PATH, **cookie_flags(sign_in))
    return response


@router.post("/logout", status_code=204)
async def logout(request: Request, accounts: _Accounts) -> Response:
    session = request.cookies.get(session_cookie_name(_sign_in(request)))
    if session:
        require_web_origin(request)
        await accounts.revoke_session(session, datetime.now(UTC))
    response = Response(status_code=204)
    response.delete_cookie(
        session_cookie_name(_sign_in(request)), **cookie_flags(_sign_in(request))
    )
    return response
